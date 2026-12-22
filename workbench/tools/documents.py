"""Offers, invoices and dunning letters rendered from HTML templates with
WeasyPrint (``specs/offer-and-invoice-documents.md``). Installations add
their stationery in ``documents/<namespace>/base.html``."""

import base64
import datetime as dt
import io

from django.conf import settings
from django.http import HttpResponse
from django.template.loader import render_to_string, select_template
from django.utils import timezone
from django.utils.http import content_disposition_header
from django.utils.text import Truncator, capfirst
from django.utils.translation import gettext as _, override

from workbench.invoices.models import Invoice
from workbench.offers.models import OfferHeading
from workbench.tools.formats import Z2, currency, hours, local_date_format
from workbench.tools.pdf import get_debtor_address, invoice_title, offers_total


ASSETS = settings.BASE_DIR / "conf" / "documents"


def css_string(text):
    """A quoted CSS string, for the content of the page's margin boxes"""
    text = str(text).replace("\\", "\\\\").replace('"', '\\"')
    return '"{}"'.format(text.replace("\n", "\\A "))


def page_numbers():
    """'Page 2 of 3' as the CSS content of a margin box"""
    page, rest = _("Page {page} of {pages}").split("{page}")
    of, end = rest.split("{pages}")
    return f"{css_string(page)} counter(page) {css_string(of)} counter(pages) {css_string(end)}"


def stationery():
    """The context every document shares"""
    return {
        "WORKBENCH": settings.WORKBENCH,
        "fonts": settings.WORKBENCH.FONTS,
        "assets": ASSETS,
        "language": settings.WORKBENCH.PDF_LANGUAGE,
        "company": settings.WORKBENCH.PDF_COMPANY,
        "address_css": css_string(settings.WORKBENCH.PDF_ADDRESS),
        "company_css": css_string(settings.WORKBENCH.PDF_COMPANY),
        "page_numbers_css": page_numbers(),
        "base_template": select_template([
            f"documents/{settings.NAMESPACE}/base.html",
            "documents/base.html",
        ]),
    }


def amount(value, *, sign=1):
    return currency(sign * value.quantize(Z2))


def service_details(service):
    """Hours and rate have their own columns, the note below the description
    says what the amount consists of"""
    has_effort = bool(service.effort_hours and service.effort_rate)
    fixed_costs = ""
    if service.cost and has_effort:
        fixed_costs = "{} {}".format(currency(service.cost), _("fixed costs"))
    elif service.cost:
        # The amount next to it
        fixed_costs = capfirst(_("fixed costs"))
    return {
        "hours": hours(service.effort_hours) if has_effort else "",
        "rate": currency(service.effort_rate) if has_effort else "",
        "note": ", ".join(
            filter(None, [service.effort_type if has_effort else "", fixed_costs])
        ),
    }


def service_rows(items, *, show_details):
    """Rows of services and headings; sections (the services after a
    heading) get a subtotal when there are two headings or more, unless
    they only have optional services, which have their own total"""
    headings = sum(1 for item in items if isinstance(item, OfferHeading))
    rows = []
    section = None

    def close_section():
        if section and section["has_subtotal"] and headings > 1:
            rows[-1]["subtotal"] = {
                "title": _("Total %(heading)s") % {"heading": section["title"]},
                "amount": amount(section["total"]),
            }

    for item in items:
        if isinstance(item, OfferHeading):
            close_section()
            section = {"title": item.title, "total": Z2, "has_subtotal": False}
            rows.append({"heading": item})
            continue
        is_optional = getattr(item, "is_optional", False)
        if section and not is_optional:
            section["total"] += item.service_cost
            section["has_subtotal"] = True
        rows.append({
            "service": item,
            "is_optional": is_optional,
            "details": service_details(item) if show_details else None,
            "amount": amount(item.service_cost),
        })
    close_section()

    # Headings stay with the following service
    groups = []
    for row in rows:
        if groups and "heading" in groups[-1][-1]:
            groups[-1].append(row)
        else:
            groups.append([row])
    return groups


def total_rows(instance):
    """The rows of the totals block before the total"""
    sign = -1 if getattr(instance, "type", None) == Invoice.CREDIT else 1
    rows = [(instance.subtotal_title, amount(instance.subtotal, sign=sign))]
    if instance.discount:
        rows.append((_("discount"), amount(instance.discount, sign=-sign)))
    if getattr(instance, "down_payment_total", None):
        if down_payments := list(instance.down_payment_invoices.all()):
            rows.extend(
                (
                    "{}: {} ({})".format(
                        _("Down payment"),
                        # Without the internal owner
                        Truncator(f"{invoice.code} {invoice.title}").chars(60),
                        local_date_format(invoice.invoiced_on)
                        if invoice.invoiced_on
                        else _("NO DATE YET"),
                    ),
                    amount(invoice.total_excl_tax, sign=-sign),
                )
                for invoice in down_payments
            )
        else:
            # Cancelling released the down payments, the document stays as
            # it was sent
            rows.append((
                _("Down payments"),
                amount(instance.down_payment_total, sign=-sign),
            ))
    if instance.liable_to_vat:
        rows.append((
            "{:0.1f}% {}".format(instance.tax_rate, _("tax")),
            amount(instance.tax_amount, sign=sign),
        ))
    return {
        "rows": rows if len(rows) > 1 else [],
        "title": instance.total_title,
        "total": amount(instance.total, sign=sign),
    }


def date_or_missing(day):
    return local_date_format(day) if day else None


def offer_context(offer, *, items=None, version=None, signature_line=False):
    if items is None:
        items = offer.items()
    services = [item for item in items if not isinstance(item, OfferHeading)]
    optional_total = sum(
        (service.service_cost for service in services if service.is_optional), Z2
    )
    agreement = settings.WORKBENCH.PDF_OFFER_AGREEMENT if signature_line else None
    return {
        "offer": offer,
        "title": offer.title,
        "watermark": ""
        if offer.status in {offer.OFFERED, offer.ACCEPTED}
        else offer.get_status_display(),
        "postal_address": offer.postal_address,
        "meta": [
            (capfirst(_("offer")), offer.code),
            (capfirst(_("date")), date_or_missing(offer.offered_on)),
            (_("Our reference"), offer.owned_by.get_full_name()),
            (capfirst(_("valid until")), date_or_missing(offer.valid_until)),
            *([(_("Version of"), local_date_format(version))] if version else []),
        ],
        "groups": service_rows(items, show_details=offer.show_service_details),
        "show_details": offer.show_service_details,
        "totals": total_rows(offer),
        "optional_total": {
            "title": offer.optional_total_title,
            "amount": currency(optional_total),
        }
        if optional_total
        else None,
        "terms": settings.WORKBENCH.PDF_OFFER_TERMS,
        "agreement": {
            "customer": agreement[0] % offer.project.customer.name,
            "text": agreement[1],
            "lines": agreement[2],
        }
        if agreement
        else None,
    }


def qr_bill(invoice):
    """The QR bill as a data URL of its SVG"""
    from qrbill.bill import QRBill, StructuredAddress

    debtor, remarks = get_debtor_address(invoice.postal_address)
    bill = QRBill(
        amount=str(invoice.total),
        # References etc. below the address go along with the payment
        additional_information="; ".join([
            "{}: {}".format(capfirst(_("invoice")), invoice.code),
            *remarks,
        ])[:140],
        language=settings.WORKBENCH.PDF_LANGUAGE,
        **settings.WORKBENCH.QRBILL,
    )
    if debtor:
        bill.debtor = StructuredAddress(**debtor)
    with io.StringIO() as buf:
        bill.as_svg(buf)
        svg = buf.getvalue()
    return f"data:image/svg+xml;base64,{base64.b64encode(svg.encode()).decode()}"


def invoice_context(invoice, *, qr=True):
    payment = None
    # Nothing to pay when down payments cover the total (like the mail
    # proposal's is_due and the QR bill below)
    if invoice.type == invoice.CREDIT or invoice.total > 0:
        payment = (
            settings.WORKBENCH.PDF_CREDIT
            if invoice.type == invoice.CREDIT
            else settings.WORKBENCH.PDF_INVOICE_PAYMENT
        ) % {
            "code": invoice.code,
            "due": local_date_format(invoice.due_on)
            if invoice.due_on
            else _("NO DATE YET"),
        }
    show_qr = (
        qr
        and getattr(settings.WORKBENCH, "QRBILL", None)
        and invoice.total > 0
        # Cancelled invoices aren't to be paid
        and invoice.status != invoice.CANCELED
    )
    return {
        "invoice": invoice,
        "title": invoice.title,
        "watermark": ""
        if invoice.status in {invoice.SENT, invoice.PAID}
        else invoice.get_status_display(),
        "postal_address": invoice.postal_address,
        "meta": [
            (capfirst(invoice_title(invoice)), invoice.code),
            (capfirst(_("date")), date_or_missing(invoice.invoiced_on)),
            (_("Our reference"), invoice.owned_by.get_full_name()),
            ("MwSt.-Nr.", settings.WORKBENCH.PDF_VAT_NO),
        ],
        "service_period": invoice.service_period,
        "groups": service_rows(
            list(invoice.services.select_related("project_service")),
            show_details=invoice.show_service_details,
        ),
        "show_details": invoice.show_service_details,
        "totals": total_rows(invoice),
        "payment": payment,
        "qr_bill": qr_bill(invoice) if show_qr else None,
    }


def letter_date(day):
    return "Zürich, %s" % local_date_format(day)


def render_html(template, context):
    return render_to_string(template, {**stationery(), **context})


def write_pdf(*htmls):
    """One PDF of several documents; their page numbers start at 1 each"""
    from weasyprint import HTML
    from weasyprint.text.fonts import FontConfiguration

    font_config = FontConfiguration()
    documents = [
        HTML(string=html, base_url=str(ASSETS)).render(font_config=font_config)
        for html in htmls
    ]
    pages = [page for document in documents for page in document.pages]
    return documents[0].copy(pages).write_pdf()


def offer_html(offer, **kwargs):
    return render_html("documents/offer.html", offer_context(offer, **kwargs))


def invoice_html(invoice, **kwargs):
    return render_html("documents/invoice.html", invoice_context(invoice, **kwargs))


def render_offer(offer, *, signature_line=False, items=None, version=None):
    with override(settings.WORKBENCH.PDF_LANGUAGE):
        return write_pdf(
            offer_html(
                offer, items=items, version=version, signature_line=signature_line
            )
        )


def render_offers(*, project, offers, signature_line=False, version=None):
    """A cover letter and the offers of a project; offers of earlier
    states (``version`` is a datetime) have their ``history_items``"""
    with override(settings.WORKBENCH.PDF_LANGUAGE):
        total = offers_total(offers)
        cover = render_html(
            "documents/offers.html",
            {
                "title": project.title,
                "postal_address": offers[-1].postal_address,
                "date": letter_date(
                    timezone.localtime(version).date() if version else dt.date.today()
                ),
                "project": project,
                "offers": [
                    {
                        "title": offer.title,
                        "offered_on": date_or_missing(offer.offered_on),
                        "total": currency(offer.total_excl_tax),
                    }
                    for offer in offers
                ],
                "totals": {
                    "rows": [
                        (offers[0].subtotal_title, currency(total["subtotal"])),
                        *(
                            ("{:0.1f}% {}".format(rate, _("tax")), currency(value))
                            for rate, value in total["taxes"]
                        ),
                    ]
                    if total["taxes"]
                    else [],
                    "title": total["title"],
                    "total": currency(total["total"]),
                },
            },
        )
        return write_pdf(
            cover,
            *(
                offer_html(
                    offer,
                    items=getattr(offer, "history_items", None),
                    version=version,
                    # Below the last offer
                    signature_line=signature_line and index == len(offers) - 1,
                )
                for index, offer in enumerate(offers)
            ),
        )


def render_invoice(invoice, *, qr=True):
    with override(settings.WORKBENCH.PDF_LANGUAGE):
        return write_pdf(invoice_html(invoice, qr=qr))


def render_invoices(invoices):
    with override(settings.WORKBENCH.PDF_LANGUAGE):
        return write_pdf(*(invoice_html(invoice) for invoice in invoices))


def render_dunning_letter(invoices):
    invoices = list(invoices)
    with override(settings.WORKBENCH.PDF_LANGUAGE):
        letter = render_html(
            "documents/dunning_letter.html",
            {
                "title": "Zahlungserinnerung",
                # The newest address, it may have changed since older invoices
                "postal_address": max(
                    invoices, key=lambda i: (i.invoiced_on, i.pk)
                ).postal_address,
                "date": letter_date(dt.date.today()),
                "invoices": [
                    {
                        # Customers pay by number
                        "title": f"{invoice.code} {invoice.title}",
                        "invoiced_on": local_date_format(invoice.invoiced_on),
                        "total": currency(invoice.total),
                    }
                    for invoice in invoices
                ],
                "several": len(invoices) > 1,
            },
        )
        return write_pdf(letter, *(invoice_html(invoice) for invoice in invoices))


def document_response(content, filename, *, as_attachment=False):
    response = HttpResponse(content, content_type="application/pdf")
    response["Content-Disposition"] = content_disposition_header(
        as_attachment, f"{filename}.pdf"
    )
    return response


def use_weasyprint(request):
    """Compare the renderers until WeasyPrint replaces reportlab"""
    return request.GET.get("renderer") == "weasyprint"
