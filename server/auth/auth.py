"""Who is making the request.

Brain has no login: every request acts as one fixed user. Routes still take the user ID
through the current_user dependency, and tasks, projects and deployments are still saved
per user (workspace/<user_id>/), so real accounts can be added later by changing only
current_user.
"""

# Names the user's folder: workspace/<user_id>.
USER_ID = "admin"


def current_user() -> str:
    return USER_ID
