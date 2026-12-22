import signal
import time

from django.core.management.base import BaseCommand

from ._deploy_common import service

HEARTBEAT = "state/worker_heartbeat"


class Command(BaseCommand):
    help = (
        "Run queued deployments (INJA_RELEASE_RUNNER=external). With --once it "
        "processes the queue and exits, for cron. Without it, it keeps running, "
        "for systemd, supervisor or Docker."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--once",
            action="store_true",
            help="Process the queue once and exit (for cron).",
        )
        parser.add_argument(
            "--interval",
            type=float,
            default=5.0,
            help="Seconds between queue checks when running continuously (default 5).",
        )

    def handle(self, *args, **options):
        deployer = service()
        if deployer.config.runner != "external":
            self.stderr.write(
                "Note: INJA_RELEASE_RUNNER is not 'external'; web processes also run "
                "deployments. The shared lock keeps them from running twice."
            )
        heartbeat = deployer.data_dir / HEARTBEAT
        if options["once"]:
            heartbeat.touch()
            # Quiet by default, so cron does not send mail for every run.
            if not deployer.run_pending() and options["verbosity"] > 1:
                self.stdout.write("Another deployment is running; nothing to do now.")
            return

        stopping = []

        def stop(signum, frame):
            stopping.append(signum)

        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        self.stdout.write(f"Waiting for deployments in {deployer.data_dir} (Ctrl+C stops).")
        while not stopping:
            heartbeat.touch()
            deployer.run_pending()
            deadline = time.monotonic() + options["interval"]
            while not stopping and time.monotonic() < deadline:
                time.sleep(0.2)
        self.stdout.write("Worker stopped.")
