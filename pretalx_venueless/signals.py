from contextlib import suppress

from django.dispatch import receiver
from django.template.loader import get_template
from django.urls import resolve, reverse
from django.utils.translation import gettext_lazy as _

from pretalx.cfp.signals import html_above_profile_page, html_above_submission_list
from pretalx.common.signals import activitylog_display
from pretalx.orga.signals import event_copy_data, nav_event_settings
from pretalx.schedule.signals import schedule_release

from .models import VenuelessSettings
from .venueless import push_to_venueless


@receiver(schedule_release, dispatch_uid="pretalx_venueless_schedule_release")
def on_schedule_release(sender, schedule, user, **kwargs):
    venueless_settings = VenuelessSettings.for_event(sender)
    if not venueless_settings:
        return
    if not (venueless_settings.url and venueless_settings.token):
        return
    with suppress(Exception):
        push_to_venueless(sender, venueless_settings)


@receiver(nav_event_settings, dispatch_uid="pretalx_venueless_nav_settings")
def navbar_info(sender, request, **kwargs):
    url = resolve(request.path_info)

    if not request.user.has_perm("event.update_event", request.event):
        return []

    return [
        {
            "label": _("Venueless"),
            "url": reverse(
                "plugins:pretalx_venueless:settings",
                kwargs={"event": request.event.slug},
            ),
            "active": url.namespace == "plugins:pretalx_venueless"
            and url.url_name == "settings",
        }
    ]


@receiver(html_above_profile_page, dispatch_uid="pretalx_venueless_profile_page_join")
def profile_page_join(sender, request, **kwargs):
    return render_join_link(sender, request)


@receiver(
    html_above_submission_list, dispatch_uid="pretalx_venueless_submission_page_join"
)
def submission_page_join(sender, request, **kwargs):
    return render_join_link(sender, request)


def render_join_link(event, request):
    if (
        request.user.is_anonymous
        or not event.talks.filter(speakers__user=request.user).exists()
    ):
        return
    venueless_settings = VenuelessSettings.for_event(event)
    if (
        not venueless_settings
        or not venueless_settings.secret
        or not venueless_settings.show_join_link
    ):
        return

    template = get_template("pretalx_venueless/join_link.html")
    ctx = {
        "event": event,
        "user": request.user,
        "venueless_settings": venueless_settings,
    }
    return template.render(ctx, request=request)


@receiver(event_copy_data, dispatch_uid="pretalx_venueless_copy_data")
def copy_event_settings(sender, other, **kwargs):
    # Token, URLs and JWT secrets identify one venueless world, so only
    # the join button settings travel to the new event.
    old_settings = VenuelessSettings.objects.filter(event__slug__iexact=other).first()
    if not old_settings:
        return
    join_start = old_settings.join_start
    if join_start:
        join_start += sender.date_from - old_settings.event.date_from
    VenuelessSettings.objects.create(
        event=sender,
        show_join_link=old_settings.show_join_link,
        join_start=join_start,
        join_text=old_settings.join_text,
    )


@receiver(activitylog_display, dispatch_uid="pretalx_venueless_activitylog_display")
def venueless_activitylog_display(sender, activitylog, **kwargs):
    return {
        "pretalx_venueless.settings.changed": _(
            "The Venueless settings have been modified."
        )
    }.get(activitylog.action_type)
