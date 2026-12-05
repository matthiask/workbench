import datetime as dt

from workbench.invoices.utils import recurring
from workbench.reporting.key_data import key_data_date_range
from workbench.reporting.models import Accruals


def create_accruals_for_last_month():
    """Recompute the accruals of every month-end the key data shows and of
    the one before (the base of its first month's delta), so that late
    changes show in their own month"""
    today = dt.date.today()
    start = key_data_date_range(today)[0]

    for day in recurring(start, "monthly"):
        if day > today:
            break
        Accruals.objects.for_cutoff_date(day - dt.timedelta(days=1))
