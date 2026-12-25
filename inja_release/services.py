"""
Service class for managing updates.

This module provides the UpdateService class that handles all update operations
including checking for updates, applying updates, and rollback.
"""

import hashlib
import logging
import requests
import json
from datetime import timedelta
from typing import Dict, Any, Optional
from django.conf import settings
from django.utils import timezone
from django.db import transaction
from django.core.management import call_command
from pathlib import Path
import shutil
import subprocess
import sys

from .models import UpdateSettings, UpdateHistory, UpdateLog

logger = logging.getLogger(__name__)


class UpdateCheckError(Exception):
    """Exception raised when update check fails."""
    pass


class UpdateError(Exception):
    """Exception raised when update application fails."""
    pass


def _path_inside(base: Path, path: Any) -> Path:
    """
    Return base / path for a path that comes from the update JSON.

    Raises:
        UpdateError: If path is empty, absolute, has "..", is base itself, or
            leaves base through a symlink
    """
    base = Path(base)
    full_path = base / str(path or '')
    resolved, root = full_path.resolve(), base.resolve()
    if (
        Path(str(path)).is_absolute()
        or '..' in Path(str(path)).parts
        or resolved == root
        or not resolved.is_relative_to(root)
    ):
        raise UpdateError(f'Path is outside the project: {path}')
    return full_path


def _get_https(url: str, timeout: int) -> requests.Response:
    """
    Return the response of a GET request made over https only.

    Raises:
        UpdateError: If url, or an address it redirects to, is not https
        requests.RequestException: If the request fails
    """
    if not url.lower().startswith('https://'):
        raise UpdateError(f'Only https URLs are allowed: {url}')
    response = requests.get(url, timeout=timeout)
    for step in [*response.history, response]:
        if not step.url.lower().startswith('https://'):
            raise UpdateError(f'Only https URLs are allowed: {step.url}')
    response.raise_for_status()
    return response


class UpdateService:
    """
    Service for managing application updates.
    
    This service handles:
    - Checking for available updates
    - Applying updates (migrations, files, folders, scripts)
    - Rolling back updates
    
    Example:
        >>> service = UpdateService()
        >>> result = service.check_for_updates(force=True)
        >>> if result['update_available']:
        ...     service.apply_update('1.1.0', user=request.user)
    """
    
    def __init__(self):
        """Initialize the UpdateService."""
        self.settings = UpdateSettings.get_settings()
    
    def check_for_updates(self, force: bool = False) -> Dict[str, Any]:
        """
        Check for available updates.
        
        Args:
            force (bool): Force check even if check interval hasn't passed
            
        Returns:
            dict: Update check result containing:
                - update_available (bool): Whether an update is available
                - latest_version (str): Latest available version
                - current_version (str): Current version
                - updates (list): List of available updates
                
        Raises:
            UpdateCheckError: If update check fails
        """
        # Check if enough time has passed since last check
        if not force and self.settings.last_check:
            next_check = self.settings.last_check + timedelta(
                minutes=self.settings.check_interval
            )
            
            if timezone.now() < next_check:
                return {
                    'update_available': self.settings.update_available,
                    'latest_version': self.settings.latest_version,
                    'current_version': self.settings.current_version,
                    'updates': []
                }
        
        # Check if update URL is configured
        if not self.settings.update_url:
            logger.warning('Update URL is not configured')
            return {
                'update_available': False,
                'latest_version': self.settings.current_version,
                'current_version': self.settings.current_version,
                'updates': []
            }
        
        try:
            # Fetch update information from URL
            logger.info(f'Checking for updates from: {self.settings.update_url}')
            response = _get_https(self.settings.update_url, timeout=10)
            
            # Parse JSON response
            data = response.json()
            
            # Update settings
            self.settings.latest_version = data.get('latest_version', self.settings.current_version)
            self.settings.current_version = data.get('current_version', self.settings.current_version)
            self.settings.update_available = data.get('update_available', False)
            self.settings.last_check = timezone.now()
            self.settings.save()
            
            logger.info(f'Update check completed. Latest version: {self.settings.latest_version}')
            
            return {
                'update_available': self.settings.update_available,
                'latest_version': self.settings.latest_version,
                'current_version': self.settings.current_version,
                'updates': data.get('updates', [])
            }
            
        except requests.RequestException as e:
            logger.error(f'Error checking for updates: {str(e)}', exc_info=True)
            raise UpdateCheckError(f'خطا در بررسی بروزرسانی: {str(e)}')
        except json.JSONDecodeError as e:
            logger.error(f'Error parsing update JSON: {str(e)}', exc_info=True)
            raise UpdateCheckError(f'خطا در خواندن فایل بروزرسانی: {str(e)}')
        except Exception as e:
            logger.error(f'Unexpected error checking for updates: {str(e)}', exc_info=True)
            raise UpdateCheckError(f'خطای غیرمنتظره در بررسی بروزرسانی: {str(e)}')
    
    @transaction.atomic
    def apply_update(self, version: str, user: Optional[Any] = None) -> UpdateHistory:
        """
        Apply an update.
        
        Args:
            version (str): Version to apply
            user (User): User initiating the update
            
        Returns:
            UpdateHistory: Update history record
            
        Raises:
            UpdateError: If update application fails
        """
        # Create update history record
        update_history = UpdateHistory.objects.create(
            version=version,
            update_type=self.settings.update_mode,
            status='in_progress',
            started_at=timezone.now(),
            created_by=user
        )
        
        try:
            # Get update information
            update_info = self._get_update_info(version)
            
            if not update_info:
                raise UpdateError(f'اطلاعات بروزرسانی برای نسخه {version} یافت نشد')
            
            # Apply changes
            changes_applied = []
            for change in update_info.get('changes', []):
                try:
                    self._apply_change(change, update_history)
                    changes_applied.append(change)
                except Exception as e:
                    logger.error(f'Error applying change: {change.get("type")} - {str(e)}', exc_info=True)
                    raise UpdateError(f'خطا در اعمال تغییر: {change.get("type")} - {str(e)}')
            
            # Update current version
            self.settings.current_version = version
            self.settings.update_available = False
            self.settings.save()
            
            # Mark as completed
            update_history.status = 'completed'
            update_history.completed_at = timezone.now()
            update_history.changes_applied = changes_applied
            update_history.save()
            
            logger.info(f'Update {version} applied successfully')
            
            return update_history
            
        except Exception as e:
            # Mark as failed
            update_history.status = 'failed'
            update_history.error_message = str(e)
            update_history.completed_at = timezone.now()
            update_history.save()
            
            logger.error(f'Error applying update {version}: {str(e)}', exc_info=True)
            raise UpdateError(f'خطا در اعمال بروزرسانی: {str(e)}')
    
    def _get_update_info(self, version: str) -> Optional[Dict[str, Any]]:
        """
        Get update information for a specific version.
        
        Args:
            version (str): Version to get info for
            
        Returns:
            dict: Update information or None if not found
        """
        try:
            response = _get_https(self.settings.update_url, timeout=10)
            data = response.json()
            
            # Find update for this version
            for update in data.get('updates', []):
                if update.get('version') == version:
                    return update
            
            return None
            
        except UpdateError:
            raise
        except Exception as e:
            logger.error(f'Error getting update info: {str(e)}', exc_info=True)
            return None
    
    def _apply_change(self, change: Dict[str, Any], update_history: UpdateHistory) -> None:
        """
        Apply a single change.
        
        Args:
            change (dict): Change information
            update_history (UpdateHistory): Update history record
        """
        change_type = change.get('type')
        
        if change_type == 'migration':
            self._apply_migration(change, update_history)
        elif change_type == 'folder':
            self._apply_folder_change(change, update_history)
        elif change_type == 'file':
            self._apply_file_change(change, update_history)
        elif change_type == 'script':
            self._apply_script(change, update_history)
        elif change_type == 'config':
            self._apply_config_change(change, update_history)
        else:
            logger.warning(f'Unknown change type: {change_type}')
    
    def _apply_migration(self, change: Dict[str, Any], update_history: UpdateHistory) -> None:
        """
        Apply a migration change.
        
        Args:
            change (dict): Migration change information
            update_history (UpdateHistory): Update history record
        """
        app = change.get('app')
        migration_file = change.get('file', '')
        
        try:
            logger.info(f'Applying migration: {app} - {migration_file}')
            
            # Run migration
            call_command('migrate', app, verbosity=0)
            
            # Log success
            UpdateLog.objects.create(
                update_history=update_history,
                step=f'migration_{app}_{migration_file}',
                status='success',
                message=f'Migration {migration_file} برای {app} با موفقیت اجرا شد'
            )
            
        except Exception as e:
            # Log error
            UpdateLog.objects.create(
                update_history=update_history,
                step=f'migration_{app}_{migration_file}',
                status='error',
                message=f'خطا در اجرای migration: {str(e)}'
            )
            raise
    
    def _apply_folder_change(self, change: Dict[str, Any], update_history: UpdateHistory) -> None:
        """
        Apply a folder change (create/delete).
        
        Args:
            change (dict): Folder change information
            update_history (UpdateHistory): Update history record
        """
        action = change.get('action')
        folder_path = change.get('path')
        
        try:
            full_path = _path_inside(settings.BASE_DIR, folder_path)
            if action == 'create':
                full_path.mkdir(parents=True, exist_ok=True)
                message = f'فولدر {folder_path} ایجاد شد'
            elif action == 'delete':
                if full_path.exists():
                    # Backup if needed
                    if change.get('backup'):
                        self._backup_folder(full_path, update_history)
                    shutil.rmtree(full_path)
                    message = f'فولدر {folder_path} حذف شد'
                else:
                    message = f'فولدر {folder_path} وجود ندارد'
            else:
                raise ValueError(f'Unknown folder action: {action}')
            
            UpdateLog.objects.create(
                update_history=update_history,
                step=f'folder_{action}_{folder_path}',
                status='success',
                message=message
            )
            
        except Exception as e:
            UpdateLog.objects.create(
                update_history=update_history,
                step=f'folder_{action}_{folder_path}',
                status='error',
                message=f'خطا در تغییر فولدر: {str(e)}'
            )
            raise
    
    def _apply_file_change(self, change: Dict[str, Any], update_history: UpdateHistory) -> None:
        """
        Apply a file change (update).
        
        Args:
            change (dict): File change information
            update_history (UpdateHistory): Update history record
        """
        action = change.get('action', 'update')
        file_path = change.get('path')
        backup = change.get('backup', False)
        
        try:
            full_path = _path_inside(settings.BASE_DIR, file_path)
            if action == 'update':
                # Download and check the file before anything changes on disk
                download_url = change.get('download_url')
                if download_url:
                    sha256 = change.get('sha256')
                    if not sha256:
                        raise UpdateError(f'Missing sha256 for {file_path}')
                    response = _get_https(download_url, timeout=30)
                    if hashlib.sha256(response.content).hexdigest() != str(sha256).lower():
                        raise UpdateError(f'sha256 mismatch for {file_path}')
                
                # Backup if needed
                if backup and full_path.exists():
                    backup_path = self._backup_file(full_path, update_history)
                    UpdateLog.objects.create(
                        update_history=update_history,
                        step=f'backup_{file_path}',
                        status='success',
                        message=f'فایل {file_path} پشتیبان‌گیری شد',
                        details={'backup_path': str(backup_path)}
                    )
                
                if download_url:
                    # Create directory if needed
                    full_path.parent.mkdir(parents=True, exist_ok=True)
                    
                    # Write file
                    with open(full_path, 'wb') as f:
                        f.write(response.content)
                    
                    message = f'فایل {file_path} به‌روزرسانی شد'
                else:
                    message = f'فایل {file_path} نیاز به به‌روزرسانی دارد (URL دانلود موجود نیست)'
                    
            elif action == 'delete':
                if full_path.exists():
                    if backup:
                        self._backup_file(full_path, update_history)
                    full_path.unlink()
                    message = f'فایل {file_path} حذف شد'
                else:
                    message = f'فایل {file_path} وجود ندارد'
            else:
                raise ValueError(f'Unknown file action: {action}')
            
            UpdateLog.objects.create(
                update_history=update_history,
                step=f'file_{action}_{file_path}',
                status='success',
                message=message
            )
            
        except Exception as e:
            UpdateLog.objects.create(
                update_history=update_history,
                step=f'file_{action}_{file_path}',
                status='error',
                message=f'خطا در تغییر فایل: {str(e)}'
            )
            raise
    
    def _apply_script(self, change: Dict[str, Any], update_history: UpdateHistory) -> None:
        """
        Apply a script change.
        
        Args:
            change (dict): Script change information
            update_history (UpdateHistory): Update history record
        """
        script_file = change.get('file')
        
        try:
            script_path = _path_inside(
                Path(settings.BASE_DIR) / 'updates' / 'scripts', script_file
            )
            if not script_path.exists():
                raise FileNotFoundError(f'Script file not found: {script_file}')
            
            # Execute script
            logger.info(f'Executing script: {script_file}')
            
            result = subprocess.run(
                [sys.executable, str(script_path)],
                cwd=settings.BASE_DIR,
                capture_output=True,
                text=True,
                timeout=300  # 5 minutes timeout
            )
            
            if result.returncode == 0:
                UpdateLog.objects.create(
                    update_history=update_history,
                    step=f'script_{script_file}',
                    status='success',
                    message=f'Script {script_file} با موفقیت اجرا شد',
                    details={'output': result.stdout}
                )
            else:
                raise Exception(f'Script failed with return code {result.returncode}: {result.stderr}')
                
        except subprocess.TimeoutExpired:
            UpdateLog.objects.create(
                update_history=update_history,
                step=f'script_{script_file}',
                status='error',
                message=f'Script {script_file} به دلیل timeout متوقف شد'
            )
            raise
        except Exception as e:
            UpdateLog.objects.create(
                update_history=update_history,
                step=f'script_{script_file}',
                status='error',
                message=f'خطا در اجرای script: {str(e)}'
            )
            raise
    
    def _apply_config_change(self, change: Dict[str, Any], update_history: UpdateHistory) -> None:
        """
        Apply a config change.
        
        Args:
            change (dict): Config change information
            update_history (UpdateHistory): Update history record
        """
        # This will be implemented later if needed
        pass
    
    def _backup_file(self, file_path: Path, update_history: UpdateHistory) -> Path:
        """
        Backup a file before update/delete.
        
        Args:
            file_path (Path): Path to file to backup
            update_history (UpdateHistory): Update history record
            
        Returns:
            Path: Path to backup file
        """
        backup_dir = Path(settings.BASE_DIR) / 'backups' / f'update_{update_history.id}'
        backup_dir.mkdir(parents=True, exist_ok=True)
        
        # Create relative backup path
        relative_path = file_path.relative_to(settings.BASE_DIR)
        backup_path = backup_dir / relative_path
        backup_path.parent.mkdir(parents=True, exist_ok=True)
        
        # Copy file
        shutil.copy2(file_path, backup_path)
        
        return backup_path
    
    def _backup_folder(self, folder_path: Path, update_history: UpdateHistory) -> Path:
        """
        Backup a folder before deletion.
        
        Args:
            folder_path (Path): Path to folder to backup
            update_history (UpdateHistory): Update history record
            
        Returns:
            Path: Path to backup folder
        """
        backup_dir = Path(settings.BASE_DIR) / 'backups' / f'update_{update_history.id}'
        backup_dir.mkdir(parents=True, exist_ok=True)
        
        # Create relative backup path
        relative_path = folder_path.relative_to(settings.BASE_DIR)
        backup_path = backup_dir / relative_path
        
        # Copy folder
        shutil.copytree(folder_path, backup_path, dirs_exist_ok=True)
        
        return backup_path
    
    def rollback(self, update_history_id: int) -> UpdateHistory:
        """
        Rollback an update.
        
        Args:
            update_history_id (int): ID of update history to rollback
            
        Returns:
            UpdateHistory: Updated history record
            
        Raises:
            UpdateError: If rollback fails
        """
        try:
            update_history = UpdateHistory.objects.get(id=update_history_id)
            
            if update_history.status != 'completed':
                raise UpdateError('فقط بروزرسانی‌های تکمیل شده قابل بازگشت هستند')
            
            if not update_history.rollback_data:
                raise UpdateError('داده‌های بازگشت موجود نیست')
            
            # Mark as rolling back
            update_history.status = 'in_progress'
            update_history.save()
            
            rollback_data = update_history.rollback_data
            
            # Restore files from backup
            backup_dir = Path(settings.BASE_DIR) / 'backups' / f'update_{update_history.id}'
            if backup_dir.exists():
                for backup_file in backup_dir.rglob('*'):
                    if backup_file.is_file():
                        relative_path = backup_file.relative_to(backup_dir)
                        original_path = Path(settings.BASE_DIR) / relative_path
                        
                        # Restore file
                        original_path.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(backup_file, original_path)
                        
                        UpdateLog.objects.create(
                            update_history=update_history,
                            step=f'rollback_restore_{relative_path}',
                            status='success',
                            message=f'فایل {relative_path} بازگردانی شد'
                        )
            
            # Rollback migrations if needed
            if 'migrations' in rollback_data:
                for migration_info in rollback_data['migrations']:
                    app = migration_info.get('app')
                    migration_name = migration_info.get('migration')
                    
                    try:
                        call_command('migrate', app, migration_name, verbosity=0)
                        UpdateLog.objects.create(
                            update_history=update_history,
                            step=f'rollback_migration_{app}_{migration_name}',
                            status='success',
                            message=f'Migration {migration_name} برای {app} بازگردانی شد'
                        )
                    except Exception as e:
                        UpdateLog.objects.create(
                            update_history=update_history,
                            step=f'rollback_migration_{app}_{migration_name}',
                            status='error',
                            message=f'خطا در بازگردانی migration: {str(e)}'
                        )
            
            # Update version
            previous_version = rollback_data.get('previous_version')
            if previous_version:
                self.settings.current_version = previous_version
                self.settings.save()
            
            # Mark as rolled back
            update_history.status = 'rolled_back'
            update_history.completed_at = timezone.now()
            update_history.save()
            
            logger.info(f'Update {update_history.version} rolled back successfully')
            
            return update_history
            
        except UpdateHistory.DoesNotExist:
            raise UpdateError(f'تاریخچه بروزرسانی با ID {update_history_id} یافت نشد')
        except Exception as e:
            if 'update_history' in locals():
                update_history.status = 'failed'
                update_history.error_message = str(e)
                update_history.completed_at = timezone.now()
                update_history.save()
            
            logger.error(f'Error rolling back update: {str(e)}', exc_info=True)
            raise UpdateError(f'خطا در بازگشت بروزرسانی: {str(e)}')

