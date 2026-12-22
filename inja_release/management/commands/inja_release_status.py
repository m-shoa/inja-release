from django.core.management.base import BaseCommand, CommandError

from ._deploy_common import describe, service, short


class Command(BaseCommand):
    help = (
        "Show recent deployments, or the details and log of one deployment."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "delivery_id",
            nargs="?",
            help="Show this deployment in detail (default: list recent deployments).",
        )
        parser.add_argument(
            "--limit", type=int, default=10, help="How many deployments to list (default 10)."
        )
        parser.add_argument(
            "--log", action="store_true", help="Also print the deployment's log file."
        )

    def handle(self, *args, **options):
        deployer = service()
        delivery_id = options["delivery_id"]
        if delivery_id:
            status = deployer.deployment_status(delivery_id)
            if status is None:
                raise CommandError(f"No deployment with the id {delivery_id}")
            statuses = [status]
        else:
            statuses = deployer.recent_statuses(options["limit"])
            if not statuses:
                self.stdout.write("No deployments recorded yet.")
                return

        if not delivery_id and not options["log"]:
            self.stdout.write(f"{'QUEUED (UTC)':<20} {'STATE':<12} {'COMMIT':<13} DELIVERY")
            for status in statuses:
                commit = short(status.deployed_revision or status.target_revision)
                queued = (status.queued_at or "")[:19].replace("T", " ")
                self.stdout.write(
                    f"{queued:<20} {status.state:<12} {commit:<13} {status.delivery_id}"
                )
            return

        for index, status in enumerate(statuses):
            if index:
                self.stdout.write("")
            for line in describe(status, deployer.data_dir):
                self.stdout.write(line)
            if options["log"] and status.log_file:
                path = deployer.data_dir / status.log_file
                self.stdout.write("")
                if path.is_file():
                    self.stdout.write(path.read_text(encoding="utf-8", errors="replace"))
                else:
                    self.stdout.write("(the log file was removed)")
