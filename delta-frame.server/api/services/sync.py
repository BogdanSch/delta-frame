from django.utils import timezone


def get_sync_status() -> dict:
    """Return the current server sync health placeholder."""
    return {
        "server_time": timezone.now(),
        "sync_healthy": True,
        "overdue_threshold_hours": 8,
    }
