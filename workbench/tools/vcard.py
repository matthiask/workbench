import re

from django.contrib import messages
from django.http import HttpResponse, HttpResponseRedirect
from django.utils.translation import gettext as _
from vobject import vCard, vcard

from workbench.tools.mails import attachment_mail


def _type(value):
    """Types are free text, vCard parameters allow neither double quotes nor
    line breaks"""
    return " ".join(value.replace('"', "").split())


def person_to_vcard(person):
    v = vCard()
    v.add("n")
    v.n.value = vcard.Name(family=person.family_name, given=person.given_name)
    v.add("fn")
    v.fn.value = person.full_name

    if person.organization and not person.organization.is_private_person:
        v.add("org").value = [person.organization.name]
    if person.job_title:
        v.add("title").value = person.job_title
    if person.year_of_birth_unknown and person.date_of_birth:
        # Apple's convention for birthdays without year (a leap year)
        bday = v.add("bday")
        bday.value = person.date_of_birth.replace(year=1604).isoformat()
        bday.params["X-APPLE-OMIT-YEAR"] = ["1604"]
    elif person.date_of_birth:
        v.add("bday").value = person.date_of_birth.isoformat()
    if person.notes:
        v.add("note").value = person.notes

    for phone_number in person.phonenumbers.all():
        attr = v.add("tel")
        attr.value = phone_number.phone_number
        attr.type_param = _type(phone_number.type)
    for email in person.emailaddresses.all():
        attr = v.add("email")
        attr.value = email.email
        attr.type_param = _type(email.type)
    # The organization's central details if they have none of their own
    if not person.phonenumbers.all() and (number := person.contact_phone_number):
        attr = v.add("tel")
        attr.value = number
        attr.type_param = "Work"
    if not person.emailaddresses.all() and (email := person.contact_email):
        attr = v.add("email")
        attr.value = email
        attr.type_param = "Work"
    for address in person.postaladdresses.all():
        attr = v.add("adr")
        if address.postal_address_override:
            attr.value = vcard.Address(street=address.postal_address_override)
        else:
            attr.value = vcard.Address(
                street="\n".join(
                    filter(
                        None,
                        [
                            address.address_suffix,
                            " ".join(
                                filter(None, (address.street, address.house_number))
                            ),
                            address.post_office_box,
                        ],
                    )
                ),
                code=address.postal_code,
                city=address.city,
                country=address.country.name,
                # region=
            )
        attr.type_param = _type(address.type)
    return v


def is_ios(user_agent):
    return re.search(r"(ios|ipad|iphone)", user_agent, re.IGNORECASE)


def render_vcard_response(request, vcard, subject=""):
    if is_ios(request.headers.get("User-Agent") or ""):
        mail = attachment_mail(
            ": ".join(filter(None, ("vCard", subject))),
            filename="vcard.vcf",
            content=vcard,
            mimetype="text/x-vCard",
            to=[request.user.email],
            reply_to=[request.user.email],
        )
        try:
            mail.send()
        except OSError as exc:  # Includes SMTPException
            messages.error(
                request,
                _(
                    "You seem to be using iOS. iOS does not support directly opening"
                    " vCard files. The email with the vCard could not be sent: %s"
                )
                % exc,
            )
        else:
            messages.success(
                request,
                _(
                    "You seem to be using iOS. iOS does not support directly opening"
                    " vCard files. Instead, you have been sent an email containing"
                    " the vCard to your email address, %s."
                )
                % request.user.email,
            )
        return HttpResponseRedirect(request.headers.get("Referer") or "/")

    response = HttpResponse(vcard, content_type="text/x-vCard;charset=utf-8")
    response["Content-Disposition"] = 'inline; filename="vcard.vcf"'
    return response
