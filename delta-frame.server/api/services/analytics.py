def get_dashboard_summary() -> dict:
    """Return a zeroed analytics dashboard placeholder."""
    return {
        "tools_by_status": {
            "AVAILABLE": 0,
            "IN_USE": 0,
            "MAINTENANCE": 0,
        },
        "unapproved_defects_count": 0,
        "recent_damaged_returns": 0,
        "first_pass_geometry_rate": 0.0,
    }
