import datetime as dt

from django.utils import timezone

from workbench.timer.models import Timestamp


# Hours are logged in the current week, people allowed to log late may go
# back further; a year leaves room to look something up
TIMESTAMP_LIFETIME = dt.timedelta(days=366)


def prune_timestamps():
    """Timestamps are working time data, deleted once they're no longer
    needed for logging (``specs/anonymize-users.md``)"""
    Timestamp.objects.filter(
        created_at__lt=timezone.now() - TIMESTAMP_LIFETIME
    ).delete()
