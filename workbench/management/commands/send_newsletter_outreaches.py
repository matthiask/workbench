from django.core.management.base import BaseCommand

from workbench.contacts.tasks import send_newsletter_outreaches


class Command(BaseCommand):
    help = "Send approved newsletter outreaches via Brevo"

    def handle(self, **options):
        send_newsletter_outreaches()
