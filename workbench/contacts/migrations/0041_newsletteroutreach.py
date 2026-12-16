import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("contacts", "0040_organization_notes_fts"),
    ]

    operations = [
        migrations.CreateModel(
            name="NewsletterOutreach",
            fields=[
                (
                    "id",
                    models.AutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("email", models.EmailField(max_length=254, verbose_name="email")),
                (
                    "given_name",
                    models.CharField(max_length=200, verbose_name="given name"),
                ),
                (
                    "family_name",
                    models.CharField(max_length=200, verbose_name="family name"),
                ),
                (
                    "address",
                    models.CharField(blank=True, max_length=200, verbose_name="address"),
                ),
                (
                    "salutation",
                    models.CharField(
                        blank=True, max_length=200, verbose_name="salutation"
                    ),
                ),
                (
                    "organization_name",
                    models.CharField(
                        blank=True, max_length=200, verbose_name="organization"
                    ),
                ),
                (
                    "primary_contact_name",
                    models.CharField(
                        blank=True, max_length=200, verbose_name="primary contact name"
                    ),
                ),
                (
                    "primary_contact_email",
                    models.EmailField(
                        blank=True, max_length=254, verbose_name="primary contact email"
                    ),
                ),
                (
                    "portrait_url",
                    models.URLField(blank=True, verbose_name="portrait URL"),
                ),
                (
                    "greeting_message",
                    models.TextField(blank=True, verbose_name="greeting message"),
                ),
                (
                    "basecamp_todo_id",
                    models.BigIntegerField(
                        blank=True,
                        null=True,
                        unique=True,
                        verbose_name="Basecamp to-do ID",
                    ),
                ),
                (
                    "send_approved",
                    models.BooleanField(default=False, verbose_name="send approved"),
                ),
                (
                    "approved_at",
                    models.DateTimeField(
                        blank=True, null=True, verbose_name="approved at"
                    ),
                ),
                (
                    "email_sent",
                    models.BooleanField(default=False, verbose_name="email sent"),
                ),
                (
                    "sent_at",
                    models.DateTimeField(blank=True, null=True, verbose_name="sent at"),
                ),
                (
                    "skipped_reason",
                    models.CharField(
                        blank=True, max_length=100, verbose_name="skipped reason"
                    ),
                ),
                (
                    "created_at",
                    models.DateTimeField(
                        default=django.utils.timezone.now, verbose_name="created at"
                    ),
                ),
                (
                    "person",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="newsletter_outreaches",
                        to="contacts.person",
                        verbose_name="person",
                    ),
                ),
                (
                    "primary_contact",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="primary contact",
                    ),
                ),
            ],
            options={
                "verbose_name": "newsletter outreach",
                "verbose_name_plural": "newsletter outreaches",
                "ordering": ("-created_at", "pk"),
            },
        ),
        migrations.AddConstraint(
            model_name="newsletteroutreach",
            constraint=models.UniqueConstraint(
                condition=models.Q(("email_sent", False)),
                fields=("person", "email"),
                name="contacts_newsletteroutreach_open_person_email",
            ),
        ),
    ]
