import datetime as dt
import re
from contextlib import contextmanager
from copy import deepcopy
from decimal import Decimal as D

from django.conf import settings
from django.utils import timezone
from django.utils.http import content_disposition_header
from django.utils.text import Truncator, capfirst
from django.utils.translation import gettext as _, override
from django_countries import countries
from pdfdocument.document import (
    TA_RIGHT,
    Frame,
    MarkupParagraph,
    NextPageTemplate,
    PageTemplate,
    Paragraph,
    PDFDocument as _PDFDocument,
    RestartPageBreak,
    cm,
    colors,
    getSampleStyleSheet,
    mm,
    normalize,
    register_fonts_from_paths,
    sanitize as _sanitize,
)
from pdfdocument.utils import pdf_response as _pdf_response
from reportlab.platypus import KeepInFrame, PageBreak

from workbench.invoices.models import Invoice
from workbench.tools.formats import Z2, currency, hours, local_date_format


register_fonts_from_paths(font_name="Rep", **settings.WORKBENCH.FONTS)


def sanitize(text):
    """Escape text for ``MarkupParagraph``, after normalizing it like the
    paragraph does (NFKC turns fullwidth brackets into ``<`` and ``>``)"""
    return _sanitize(normalize(text))


Z = D("0.00")


class Empty:
    pass


def style(base, **kwargs):
    style = deepcopy(base)
    for key, value in kwargs.items():
        setattr(style, key, value)
    return style


def offers_total(offers):
    """The subtotal, the tax per rate and the total of several offers, added
    up from their own totals (they may have different tax rates)"""
    taxes = {}
    for offer in offers:
        if offer.liable_to_vat:
            taxes[offer.tax_rate] = taxes.get(offer.tax_rate, Z) + offer.tax_amount
    return {
        "subtotal": sum((offer.total_excl_tax for offer in offers), Z),
        "taxes": sorted(taxes.items()),
        "total": sum((offer.total for offer in offers), Z),
        # Including tax if any offer is liable to VAT
        "title": (
            _("Total %(currency)s incl. tax") if taxes else _("Total %(currency)s")
        )
        % {"currency": settings.WORKBENCH.CURRENCY},
    }


class PDFDocument(_PDFDocument):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("font_name", "Rep")
        kwargs.setdefault("font_size", 8.5)
        super().__init__(*args, **kwargs)
        self._watermarks = {}

    def table(self, data, columns, style=None, *, split_in_row=False):
        """``split_in_row`` for rows with long texts: those which don't fit on
        a page raise an error otherwise"""
        super().table(data, columns, style)
        self.story[-1].splitInRow = split_in_row

    def generate_style(self, *args, **kwargs):
        self.style = Empty()
        self.style.fontName = self.font_name
        self.style.fontSize = self.font_size

        self.style.normal = style(
            getSampleStyleSheet()["Normal"],
            fontName="Rep",
            fontSize=self.style.fontSize,
            firstLineIndent=0,
        )
        self.style.normalWithExtraLeading = style(
            self.style.normal,
            leading=1.75 * self.style.fontSize,
        )
        self.style.heading1 = style(
            self.style.normal,
            fontName="Rep-Bold",
            fontSize=1.25 * self.style.fontSize,
            leading=1.25 * self.style.fontSize,
        )
        self.style.heading2 = style(
            self.style.normal,
            fontName="Rep-Bold",
            fontSize=1.15 * self.style.fontSize,
            leading=1.15 * self.style.fontSize,
        )
        self.style.heading3 = style(
            self.style.normal,
            fontName="Rep-Bold",
            fontSize=1.1 * self.style.fontSize,
            leading=1.2 * self.style.fontSize,
        )

        self.style.right = style(self.style.normal, alignment=TA_RIGHT)

        self.style.small = style(self.style.normal, fontSize=self.style.fontSize * 0.9)
        self.style.smaller = style(
            self.style.normal, fontSize=self.style.fontSize * 0.75
        )
        self.style.bold = style(self.style.normal, fontName="Rep-Bold")
        self.style.paragraph = style(self.style.normal, spaceBefore=1, spaceAfter=1)
        self.style.table = (
            ("FONT", (0, 0), (-1, -1), "Rep", self.style.fontSize),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("FIRSTLINEINDENT", (0, 0), (-1, -1), 0),
            ("ALIGN", (0, 0), (-1, -1), "LEFT"),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        )
        self.style.tableServices = (
            *self.style.table,
            ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
        )
        self.style.tableAgreement = (
            *self.style.table,
            ("TOPPADDING", (0, 0), (-1, -1), 5 * mm),
            ("RIGHTPADDING", (0, 0), (-1, -1), 2 * mm),
            ("LINEBELOW", (2, 0), (2, -2), 0.2, colors.black),
            ("LINEBELOW", (4, 0), (4, -2), 0.2, colors.black),
        )

        self.style.tableHeadLine = (
            *self.style.table,
            ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
            ("RIGHTPADDING", (0, 0), (0, -1), 2 * mm),
            ("LINEABOVE", (0, 0), (-1, 0), 0.2, colors.black),
            ("LINEBELOW", (0, 0), (-1, 0), 0.2, colors.black),
            ("FONT", (0, 0), (-1, 0), "Rep-Bold", self.style.fontSize),
            ("TOPPADDING", (0, 0), (-1, 0), 1),
            ("BOTTOMPADDING", (0, 0), (-1, 0), 2),
        )

        self.style.tableHead = (
            *self.style.tableHeadLine,
            ("TOPPADDING", (0, 1), (-1, 1), 1),
        )

        self.bounds = Empty()
        self.bounds.N = 275 * mm
        self.bounds.E = 190 * mm
        self.bounds.S = 18 * mm
        self.bounds.W = 20 * mm
        self.bounds.outsideN = self.bounds.N + 5 * mm
        self.bounds.outsideS = self.bounds.S - 5 * mm
        self.style.tableColumns = (self.bounds.E - self.bounds.W - 32 * mm, 32 * mm)
        self.style.tableColumnsLeft = list(reversed(self.style.tableColumns))
        self.style.tableThreeColumns = (
            self.bounds.E - self.bounds.W - 32 * mm,
            16 * mm,
            16 * mm,
        )
        self.style.tableAgreementColumns = (
            3 * cm,
            0.5 * cm,
            6 * cm,
            0.5 * cm,
            6 * cm,
            self.bounds.E - self.bounds.W - 16 * cm,
        )

        frame_kwargs = {
            "showBoundary": self.show_boundaries,
            "leftPadding": 0,
            "rightPadding": 0,
            "topPadding": 0,
            "bottomPadding": 0,
        }

        self.address_frame = Frame(
            self.bounds.W,
            20.2 * cm,
            self.bounds.E - self.bounds.W,
            40 * mm,
            **frame_kwargs,
        )
        self.rest_frame = Frame(
            self.bounds.W,
            self.bounds.S,
            self.bounds.E - self.bounds.W,
            18.2 * cm,
            **frame_kwargs,
        )
        self.full_frame = Frame(
            self.bounds.W,
            self.bounds.S,
            self.bounds.E - self.bounds.W,
            self.bounds.N - self.bounds.S,
            **frame_kwargs,
        )
        self.bill_frame = Frame(
            0,
            0,
            21 * cm,
            10.6 * cm,
            showBoundary=False,
            leftPadding=0,
            rightPadding=0,
            topPadding=0,
            bottomPadding=0,
        )

    def init_letter(self, *, page_fn=None, page_fn_later=None):
        page_fn = page_fn or self.stationery()
        self.generate_style()
        self.doc.addPageTemplates([
            PageTemplate(
                id="First",
                frames=[self.address_frame, self.rest_frame],
                onPage=page_fn,
            ),
            PageTemplate(
                id="Later",
                frames=[self.full_frame],
                onPage=page_fn_later or page_fn,
            ),
        ])
        self.story.append(NextPageTemplate("Later"))

    def init_invoice_letter(self, *, page_fn=None, page_fn_later=None):
        page_fn = page_fn or self.stationery()
        self.generate_style()
        self.doc.addPageTemplates([
            PageTemplate(
                id="First",
                frames=[self.address_frame, self.rest_frame],
                onPage=page_fn,
            ),
            PageTemplate(
                id="QR",
                frames=[self.bill_frame],
                onPage=page_fn,
            ),
            PageTemplate(
                id="Later",
                frames=[self.full_frame],
                onPage=page_fn_later or page_fn,
            ),
        ])
        self.story.append(NextPageTemplate("Later"))

    def init_report(self, *, page_fn=None):
        page_fn = page_fn or self.stationery()
        self.generate_style()
        self.doc.addPageTemplates([
            PageTemplate(id="Page", frames=[self.full_frame], onPage=page_fn)
        ])

    def stationery(self):
        pdf = self

        def _fn(canvas, doc):
            canvas.saveState()

            if logo := settings.WORKBENCH.PDF_LOGO_SETTINGS:
                canvas.drawImage(
                    settings.BASE_DIR / "workbench" / "reporting" / "images" / logo[0],
                    pdf.bounds.W,
                    pdf.bounds.outsideN,
                    logo[1]["width"] * mm,
                    logo[1]["height"] * mm,
                )
            else:
                canvas.setFont(pdf.style.fontName + "-Bold", 10)
                canvas.drawString(
                    pdf.bounds.W, pdf.bounds.outsideN, settings.WORKBENCH.PDF_COMPANY
                )

            canvas.setFont(pdf.style.fontName, 6)
            canvas.drawString(
                pdf.bounds.W, pdf.bounds.outsideS, settings.WORKBENCH.PDF_ADDRESS
            )

            canvas.setFont(pdf.style.fontName, 6)
            canvas.drawRightString(
                pdf.bounds.E,
                pdf.bounds.outsideS,
                _("Page %d")
                % (
                    # The latest one: the numbers of earlier passes (the
                    # document is built several times) are kept too
                    doc.page - doc.restartDocPageNumbers[-1]
                    if doc.restartDocIndex
                    else doc.page
                ),
            )

            canvas.restoreState()

            pdf._watermark = pdf._watermarks.get(doc.restartDocIndex)
            pdf.draw_watermark(canvas)

        return _fn

    def watermark(self, watermark=None):
        """The watermark of the current one of several documents (separated by
        ``restart()``): pages are drawn when all of them have been added"""
        index = sum(isinstance(item, RestartPageBreak) for item in self.story)
        self._watermarks[index] = watermark

    def postal_address(self, postal_address):
        """Addresses with many lines are made smaller, the text would only
        start on the next page otherwise"""
        self.p(postal_address)
        frame = self.address_frame
        self.story.append(
            KeepInFrame(frame._width, frame._height, [self.story.pop()], mode="shrink")
        )
        self.next_frame()

    def service_description(self, service):
        # Invoice lines contain the external reference of their project's
        # service in their description (copied when invoicing, they don't
        # change afterwards)
        if stripped := service.description.strip():
            self.p(stripped)
        return bool(stripped)

    def services_row(self, service):
        is_optional = getattr(service, "is_optional", False)
        self.table(
            [
                (
                    MarkupParagraph(
                        "<b>{}</b> {}".format(
                            sanitize(service.title),
                            _("(optional)") if is_optional else "",
                        ),
                        self.style.normal,
                    ),
                    MarkupParagraph(
                        "<i>%s</i>" % currency(service.service_cost.quantize(Z)),
                        self.style.right,
                    )
                    if is_optional
                    else "",
                    "" if is_optional else currency(service.service_cost.quantize(Z)),
                )
            ],
            self.style.tableThreeColumns,
            self.style.tableServices,
        )

        self.service_description(service)
        self.spacer(1 * mm)

    def services_row_with_details(self, service):
        is_optional = getattr(service, "is_optional", False)

        self.table(
            [
                (
                    MarkupParagraph(
                        "<b>{}</b> {}".format(
                            sanitize(service.title),
                            _("(optional)") if is_optional else "",
                        ),
                        self.style.normal,
                    ),
                    "",
                    "",
                ),
            ],
            self.style.tableThreeColumns,
            self.style.tableServices,
        )
        if self.service_description(service):
            self.spacer(0.25 * mm)
        self.table(
            [
                (
                    MarkupParagraph(
                        ", ".join(
                            filter(
                                None,
                                [
                                    (
                                        f"{hours(service.effort_hours)} {sanitize(service.effort_type)} à {currency(service.effort_rate)}/h"
                                    )
                                    if service.effort_hours and service.effort_rate
                                    else "",
                                    (
                                        "{} {}".format(
                                            currency(service.cost), _("fixed costs")
                                        )
                                    )
                                    if service.cost
                                    else "",
                                ],
                            )
                        ),
                        self.style.normalWithExtraLeading,
                    ),
                    MarkupParagraph(
                        "<i>%s</i>" % currency(service.service_cost.quantize(Z)),
                        self.style.right,
                    )
                    if is_optional
                    else "",
                    "" if is_optional else currency(service.service_cost.quantize(Z)),
                ),
            ],
            self.style.tableThreeColumns,
            self.style.tableServices,
        )
        self.spacer(1 * mm)

    def heading_row(self, heading, *, first=False):
        """Headings of offers separate the services by a line, except at the
        top where the services' header has one already"""
        if not first:
            self.spacer(3 * mm)
            self.hr_mini()
        self.spacer(2 * mm)
        self.h3(heading.title)
        if heading.description.strip():
            self.spacer(1.5 * mm)
            self.p(heading.description.strip())
        self.spacer(3 * mm)

    def table_services(self, services, *, show_details=False):
        if not services:
            return

        fn = self.services_row_with_details if show_details else self.services_row
        # Services aren't split between pages (unless they don't fit on one),
        # the header and headings stay with the following service
        self.start_keeptogether()
        self.table(
            [(_("Services"), "", "")],
            self.style.tableThreeColumns,
            self.style.tableHead,
        )
        self.spacer(2 * mm)

        group_open = True
        for index, service in enumerate(services):
            if not group_open:
                self.start_keeptogether()
                group_open = True
            # Offers' headings have no amounts
            if not hasattr(service, "service_cost"):
                self.heading_row(service, first=not index)
            else:
                fn(service)
                self.end_keeptogether()
                group_open = False
        if group_open:
            self.end_keeptogether()

    def table_total(self, instance, *, optional_total=None):
        def transform(x):
            return x

        if getattr(instance, "type", None) == Invoice.CREDIT:

            def transform(x):
                return -x

        total = [
            (
                instance.subtotal_title,
                currency(transform(instance.subtotal).quantize(Z)),
            )
        ]
        if instance.discount:
            total.append((
                _("discount"),
                currency(-transform(instance.discount).quantize(Z)),
            ))
        down_payments = (
            list(instance.down_payment_invoices.all())
            if getattr(instance, "down_payment_total", None)
            else []
        )
        if getattr(instance, "down_payment_total", None) and not down_payments:
            # Cancelling released the down payments, the document stays as
            # it was sent
            total.append((
                _("Down payments"),
                currency(-transform(instance.down_payment_total).quantize(Z)),
            ))
        if down_payments:
            total.extend(
                (
                    MarkupParagraph(
                        "{}: {} ({})".format(
                            _("Down payment"),
                            # Without the internal owner
                            sanitize(
                                Truncator(f"{invoice.code} {invoice.title}").chars(60)
                            ),
                            invoice.invoiced_on.strftime("%d.%m.%Y")
                            if invoice.invoiced_on
                            else _("NO DATE YET"),
                        ),
                        self.style.normal,
                    ),
                    currency(-transform(invoice.total_excl_tax).quantize(Z)),
                )
                for invoice in down_payments
            )
        if instance.liable_to_vat:
            total.append((
                "{:0.1f}% {}".format(instance.tax_rate, _("tax")),
                currency(transform(instance.tax_amount).quantize(Z)),
            ))

        if len(total) > 1:
            self.table(total, self.style.tableColumns, self.style.tableHead)
            self.spacer(0.3 * mm)

        self.table(
            [(instance.total_title, currency(transform(instance.total).quantize(Z)))],
            self.style.tableColumns,
            self.style.tableHeadLine,
        )

        if optional_total:
            self.spacer(1 * mm)
            self.table(
                [
                    (
                        instance.optional_total_title,
                        MarkupParagraph(
                            "<i>%s</i>" % currency(optional_total), self.style.right
                        ),
                        "",
                    )
                ],
                self.style.tableThreeColumns,
                self.style.table,
            )

    def process_offer(self, offer, *, items=None, version=None):
        """``items`` and ``version`` (a datetime) are given for earlier
        states of offers, rebuilt from the audit log"""
        if items is None:
            items = offer.items()
        self.watermark(
            ""
            if offer.status in {offer.OFFERED, offer.ACCEPTED}
            else str(offer.get_status_display())
        )
        self.postal_address(offer.postal_address)
        self.h1(offer.title)
        self.spacer(2 * mm)
        self.table(
            [
                (_("offer"), offer.code),
                (
                    _("date"),
                    (
                        local_date_format(offer.offered_on)
                        if offer.offered_on
                        else MarkupParagraph(
                            "<b>%s</b>" % _("NO DATE YET"), style=self.style.bold
                        )
                    ),
                ),
                (_("Our reference"), offer.owned_by.get_full_name()),
                (
                    capfirst(_("valid until")),
                    (
                        local_date_format(offer.valid_until)
                        if offer.valid_until
                        else MarkupParagraph(
                            "<b>%s</b>" % _("NO DATE YET"), style=self.style.bold
                        )
                    ),
                ),
                *([(_("Version of"), local_date_format(version))] if version else []),
            ],
            self.style.tableColumnsLeft,
            self.style.table,
        )
        if offer.description:
            self.spacer(5 * mm)
            self.p(offer.description)
        self.spacer(2 * mm)
        services = [item for item in items if hasattr(item, "service_cost")]
        self.table_services(items, show_details=offer.show_service_details)
        self.table_total(
            offer,
            optional_total=sum(
                (service.service_cost for service in services if service.is_optional),
                Z2,
            ),
        )
        self.spacer(2 * mm)
        self.p(settings.WORKBENCH.PDF_OFFER_TERMS)

    def add_agreement(self, offer):
        if agreement := settings.WORKBENCH.PDF_OFFER_AGREEMENT:
            self.start_keeptogether()
            self.spacer(2 * mm)
            self.p(agreement[0] % offer.project.customer.name)
            self.spacer(2 * mm)
            self.p(agreement[1])
            self.spacer(4 * mm)
            self.table(
                [(a, "", "", "", "", "") for a in agreement[2]],
                self.style.tableAgreementColumns,
                self.style.tableAgreement,
            )
            self.end_keeptogether()

    def process_invoice(self, invoice, *, qr=True):
        title = invoice_title(invoice)

        self.watermark(
            ""
            if invoice.status in {invoice.SENT, invoice.PAID}
            else str(invoice.get_status_display())
        )
        self.postal_address(invoice.postal_address)
        self.h1(invoice.title)
        self.spacer(2 * mm)
        self.table(
            [
                (
                    title,
                    invoice.code,
                ),
                (
                    _("date"),
                    (
                        local_date_format(invoice.invoiced_on)
                        if invoice.invoiced_on
                        else MarkupParagraph(
                            "<b>%s</b>" % _("NO DATE YET"), style=self.style.bold
                        )
                    ),
                ),
                (_("Our reference"), invoice.owned_by.get_full_name()),
                ("MwSt.-Nr.", settings.WORKBENCH.PDF_VAT_NO),
            ],
            self.style.tableColumnsLeft,
            self.style.table,
        )
        if invoice.description:
            self.spacer(5 * mm)
            self.p(invoice.description)
        self.spacer(2 * mm)
        if invoice.service_period:
            self.p("{}: {}".format(_("Service period"), invoice.service_period))
            self.spacer()
        self.table_services(
            invoice.services.select_related("project_service"),
            show_details=invoice.show_service_details,
        )
        self.table_total(invoice)
        # Nothing to pay when down payments cover the total (like the mail
        # proposal's is_due and the QR bill below)
        if invoice.type == invoice.CREDIT or invoice.total > 0:
            self.spacer(2 * mm)
            self.p(
                (
                    settings.WORKBENCH.PDF_CREDIT
                    if invoice.type == invoice.CREDIT
                    else settings.WORKBENCH.PDF_INVOICE_PAYMENT
                )
                % {
                    "code": invoice.code,
                    "due": (
                        local_date_format(invoice.due_on)
                        if invoice.due_on
                        else _("NO DATE YET")
                    ),
                },
            )

        if (
            qr
            and getattr(settings.WORKBENCH, "QRBILL", None)
            and invoice.total > 0
            # Cancelled invoices aren't to be paid
            and invoice.status != invoice.CANCELED
        ):
            self.story.append(NextPageTemplate("QR"))
            # Also when there's enough room left on a later page
            self.story.append(PageBreak())
            self.append_qr_bill(invoice)

    def append_qr_bill(self, invoice):
        import tempfile

        from qrbill.bill import QRBill, StructuredAddress
        from svglib.svglib import svg2rlg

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

        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8") as f:
            bill.as_svg(f)
            f.seek(0)
            drawing = svg2rlg(f.name)
            self.story.append(drawing)

    def offer_pdf(self, offer, *, signature_line=False):
        self.init_letter()
        self.process_offer(offer)
        if signature_line:
            self.add_agreement(offer)
        self.generate()

    def offers_pdf(self, *, project, offers, signature_line=False, version=None):
        """Offers of earlier states (``version`` is a datetime) have their
        ``history_items``"""
        self.init_letter()
        self.postal_address(offers[-1].postal_address)
        self.p(
            "Zürich, %s"
            % local_date_format(
                timezone.localtime(version).date() if version else dt.date.today()
            )
        )
        self.spacer()
        self.h1(project.title)
        if project.description:
            self.spacer(2 * mm)
            self.p(project.description)
        self.spacer()
        self.table(
            [
                tuple(
                    capfirst(title)
                    for title in (_("offer"), _("offered on"), _("total"))
                )
            ]
            + [
                (
                    MarkupParagraph(sanitize(offer.title), self.style.normal),
                    local_date_format(offer.offered_on)
                    if offer.offered_on
                    else MarkupParagraph(
                        "<b>%s</b>" % _("NO DATE YET"), style=self.style.bold
                    ),
                    currency(offer.total_excl_tax),
                )
                for offer in offers
            ],
            (self.bounds.E - self.bounds.W - 40 * mm, 24 * mm, 16 * mm),
            (*self.style.tableHead, ("ALIGN", (1, 0), (1, -1), "LEFT")),
        )

        # The offers' own totals, they may have different tax rates
        total = offers_total(offers)
        rows = [(offers[0].subtotal_title, currency(total["subtotal"]))] + [
            ("{:0.1f}% {}".format(rate, _("tax")), currency(amount))
            for rate, amount in total["taxes"]
        ]
        if len(rows) > 1:
            self.table(rows, self.style.tableColumns, self.style.tableHead)
            self.spacer(0.3 * mm)
        self.table(
            [(total["title"], currency(total["total"]))],
            self.style.tableColumns,
            self.style.tableHeadLine,
        )

        self.restart()
        for offer in offers:
            self.init_letter()
            self.process_offer(
                offer, items=getattr(offer, "history_items", None), version=version
            )
            self.restart()

        if signature_line:
            self.add_agreement(offers[0])
        self.generate()

    def dunning_letter(self, *, invoices):
        invoices = list(invoices)

        self.init_letter()
        # The newest address, it may have changed since older invoices
        self.postal_address(
            max(invoices, key=lambda i: (i.invoiced_on, i.pk)).postal_address
        )
        self.p("Zürich, %s" % local_date_format(dt.date.today()))
        self.spacer()
        self.h1("Zahlungserinnerung")
        self.spacer()
        self.mini_html(
            (
                """\
<p>Sehr geehrte Damen und Herren</p>
<p>Bei der beiliegenden Rechnung konnten wir leider noch keinen Zahlungseingang
verzeichnen. Wir bitten Sie, den ausstehenden Betrag innerhalb von 10 Tagen auf
das angegebene Konto zu überweisen. Bei allfälligen Unstimmigkeiten setzen Sie
sich bitte mit uns in Verbindung.</p>
<p>Falls sich Ihre Zahlung mit diesem Schreiben kreuzt, bitten wir Sie, dieses
als gegenstandslos zu betrachten.</p>
<p>Freundliche Grüsse</p>
<p>%s</p>"""
                if len(invoices) == 1
                else """\
<p>Sehr geehrte Damen und Herren</p>
<p>Bei den beiliegenden Rechnungen konnten wir leider noch keinen Zahlungseingang
verzeichnen. Wir bitten Sie, die ausstehenden Beträge innerhalb von 10 Tagen auf
das angegebene Konto zu überweisen. Bei allfälligen Unstimmigkeiten setzen Sie
sich bitte mit uns in Verbindung.</p>
<p>Falls sich Ihre Zahlung mit diesem Schreiben kreuzt, bitten wir Sie, dieses
als gegenstandslos zu betrachten.</p>
<p>Freundliche Grüsse</p>
<p>%s</p>"""
            )
            % settings.WORKBENCH.PDF_COMPANY
        )
        self.spacer()
        self.table(
            [tuple(capfirst(title) for title in (_("invoice"), _("date"), _("total")))]
            + [
                (
                    # Customers pay by number
                    MarkupParagraph(
                        f"{invoice.code} {sanitize(invoice.title)}", self.style.normal
                    ),
                    local_date_format(invoice.invoiced_on),
                    currency(invoice.total),
                )
                for invoice in invoices
            ],
            (self.bounds.E - self.bounds.W - 40 * mm, 24 * mm, 16 * mm),
            (*self.style.tableHead, ("ALIGN", (1, 0), (1, -1), "LEFT")),
        )
        self.bottom_table(
            [
                (Paragraph("Beilagen", self.style.bold),),
                (Paragraph("- Rechnungen im Original", self.style.normal),),
            ],
            (self.bounds.E - self.bounds.W,),
            self.style.table,
        )
        self.restart()

        for invoice in invoices:
            self.init_invoice_letter(page_fn=self.stationery())
            self.process_invoice(invoice)
            self.restart()

    def table_columns(self, columns):
        given = sum(filter(None, columns))
        calculated = (self.bounds.E - self.bounds.W - given) / columns.count(None)
        return [calculated if col is None else col for col in columns]


def invoice_title(invoice):
    if invoice.type == invoice.DOWN_PAYMENT:
        return _("down payment invoice")
    if invoice.type == invoice.CREDIT:
        return _("credit")
    return _("invoice")


def document_filename(*parts):
    """Join the parts with underscores, replacing anything which isn't a
    letter or a digit inside the parts with dashes"""
    return "_".join(
        slug for part in parts if (slug := re.sub(r"[\W_]+", "-", str(part)).strip("-"))
    )


@override(settings.WORKBENCH.PDF_LANGUAGE)
def offer_filename(offer):
    return document_filename(
        offer.code, offer.project.customer.name, offer.project.title, _("offer")
    )


@override(settings.WORKBENCH.PDF_LANGUAGE)
def offers_filename(project):
    return document_filename(
        project.code, project.customer.name, project.title, _("offers")
    )


@override(settings.WORKBENCH.PDF_LANGUAGE)
def invoice_filename(invoice):
    return document_filename(
        invoice.code,
        invoice.customer.name,
        invoice.project.title if invoice.project else invoice.title,
        invoice_title(invoice),
    )


@contextmanager
def pdf_response(filename, *, as_attachment=True, **kwargs):
    """The PDF document and its response, built in the PDF language (only
    inside the block, error messages after it are in the user's language)"""
    with override(settings.WORKBENCH.PDF_LANGUAGE):
        kwargs["pdfdocument"] = PDFDocument
        pdf, response = _pdf_response(filename, as_attachment=as_attachment, **kwargs)
        # pdfdocument replaces underscores and non-ASCII characters with dashes
        response["Content-Disposition"] = content_disposition_header(
            as_attachment, f"{filename}.pdf"
        )
        yield pdf, response


POSTAL_CODE_AND_CITY = re.compile(
    r"^(?:(?P<before>.+?),\s*)?"
    r"(?:(?P<prefix>[A-Z]{1,2})-)?(?P<pcode>\d{4,5})\s*(?P<city>\D.*)$"
)
# E.g. "Referenz: PO 4711", "Bestellt von: Hans Muster"
LABELLED = re.compile(r"^[^\d:]{2,40}:\s*\S")
STREET_AND_HOUSE_NUMBER = re.compile(r"^(?P<street>.*?\D)\s+(?P<house_num>\d+\s?\w?)$")
# Their number isn't a house number, the line stays whole
POST_OFFICE_BOX = re.compile(
    r"^(?:postfach|case postale|casella postale|p\.?\s?o\.?\s?box)\b", re.IGNORECASE
)


def _country(line):
    """The code of a country name in the languages of the addresses, or None"""
    for language in ("de", "en", "fr", "it"):
        if code := countries.by_name(line.strip(), language=language):
            return code
    return None


# Old international vehicle registration codes used as postal prefixes
VEHICLE_CODES = {
    "A": "AT",
    "B": "BE",
    "D": "DE",
    "E": "ES",
    "F": "FR",
    "FL": "LI",
    "H": "HU",
    "I": "IT",
    "L": "LU",
    "N": "NO",
    "P": "PT",
    "S": "SE",
}


def _country_by_prefix(prefix, pcode):
    """The country of a postal code prefix (``D-``, ``DE-``), Switzerland or
    Liechtenstein without one; None for unknown prefixes and for postal codes
    without prefix which can't be Swiss (five digits)"""
    if not prefix:
        if len(pcode) != 4:
            return None
        # Liechtenstein uses Swiss postal codes, 9485 to 9498
        return "LI" if 9485 <= int(pcode) <= 9498 else "CH"
    if code := VEHICLE_CODES.get(prefix):
        return code
    return prefix if prefix in countries else None


def get_debtor_address(postal_address):
    """The structured debtor address of a QR bill (SIX, since November 2025)
    from an invoice's postal address and the lines after it, which aren't
    part of the address (e.g. a reference): ``(address, remarks)``.

    The address is the last line with a postal code and town (also after a
    post office box, ``Postfach, 3000 Bern``), the country's name below it
    for foreign addresses, street and house number above it (post office
    boxes stay whole) and the name lines; the lines after it are remarks,
    also when the payer fills in the debtor. Without postal code and town there's no debtor, the payer fills
    it in then."""
    lines = [line.strip() for line in postal_address.splitlines() if line.strip()]
    # The whole address on one line
    if len(lines) == 1:
        lines = [part.strip() for part in lines[0].split(",") if part.strip()]
    # Labelled lines are remarks wherever they are
    labelled = [line for line in lines if LABELLED.match(line)]
    lines = [line for line in lines if not LABELLED.match(line)]
    index = next(
        (
            i
            for i in reversed(range(1, len(lines)))
            if POSTAL_CODE_AND_CITY.match(lines[i])
        ),
        None,
    )
    if index is None:
        return None, labelled
    match = POSTAL_CODE_AND_CITY.match(lines[index])
    before, rest = lines[:index], lines[index + 1 :]
    country = _country(rest[0]) if rest else None
    remarks = [*labelled, *(rest[1:] if country else rest)]
    pcode, city = match["pcode"], match["city"]
    if not country:
        country = _country_by_prefix(match["prefix"], pcode)
        if not country:
            # Unknown prefix or a foreign postal code without country, the
            # payer fills in the debtor
            return None, remarks
    street = house_num = ""
    if len(before) > 1:
        street = before.pop()
        if not POST_OFFICE_BOX.match(street) and (
            number := STREET_AND_HOUSE_NUMBER.match(street)
        ):
            street, house_num = number["street"], number["house_num"]
    elif match["before"]:
        # E.g. a post office box, without street
        street = match["before"]
    return {
        "name": " ".join(before)[:70],
        "street": street[:70],
        "house_num": house_num[:16],
        "pcode": pcode,
        "city": city[:35],
        "country": country,
    }, remarks
