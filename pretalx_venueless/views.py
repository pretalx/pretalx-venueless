import datetime as dt

import jwt
import urllib3
from csp.decorators import csp_replace
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.generic import FormView

from pretalx.common.ui import Button
from pretalx.event.models import Event
from pretalx.orga.views.event import EventSettingsPermission

from .forms import VenuelessSettingsForm
from .models import VenuelessSettings
from .venueless import push_to_venueless


@method_decorator(csp_replace({"form-action": "*"}), name="dispatch")
class Settings(EventSettingsPermission, FormView):
    form_class = VenuelessSettingsForm
    template_name = "pretalx_venueless/settings.html"

    def get_success_url(self) -> str:
        return reverse(
            "plugins:pretalx_venueless:settings",
            kwargs={"event": self.request.event.slug},
        )

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["event"] = self.request.event
        if "token" in self.request.GET:
            kwargs["initial_token"] = self.request.GET.get("token")
        if "url" in self.request.GET:
            kwargs["initial_url"] = self.request.GET.get("url")
        if "returnUrl" in self.request.GET:
            kwargs["return_url"] = self.request.GET.get("returnUrl")
        return kwargs

    def get_context_data(self, **kwargs):
        data = super().get_context_data(**kwargs)
        data["connect_in_progress"] = self.request.GET.get("token")
        data["last_push"] = data["form"].instance.last_push
        if data["connect_in_progress"]:
            data["submit_buttons"] = [Button(label=_("Connect"))]
        return data

    def form_valid(self, form):
        stored = VenuelessSettings.objects.filter(pk=form.instance.pk)
        old_values = stored.values().first()
        form.save()
        if stored.values().first() != old_values:
            self.request.event.log_action(
                "pretalx_venueless.settings.changed",
                person=self.request.user,
                orga=True,
            )

        response = None
        try:
            response = push_to_venueless(self.request.event, form.instance)
        except (urllib3.exceptions.HTTPError, OSError) as e:
            messages.error(self.request, _("Unable to reach Venueless:") + f" {e}")
            return super().form_valid(form)

        if response.status >= 400:
            body = response.data.decode("utf-8", errors="replace")
            error_message = body.strip('"') if len(body) < 100 else ""
            if not error_message:
                error_message = f"HTTP {response.status}"
            messages.error(
                self.request, _("Unable to reach Venueless:") + f" {error_message}"
            )
            return super().form_valid(form)

        redirect_url = form.cleaned_data.get("return_url")
        if redirect_url and url_has_allowed_host_and_scheme(
            redirect_url,
            allowed_hosts={self.request.get_host()},
            require_https=self.request.is_secure(),
        ):
            return redirect(redirect_url)
        messages.success(self.request, _("Yay! We saved your changes."))
        return super().form_valid(form)


def check(request, event):
    e = Event.objects.filter(slug__iexact=event).first()
    response = HttpResponse("")
    if not e or "pretalx_venueless" not in e.plugin_list:
        response.status_code = 404
    response.headers["Access-Control-Allow-Origin"] = "*"
    return response


@method_decorator(xframe_options_exempt, "dispatch")
class SpeakerJoin(View):
    def post(self, request, *args, **kwargs):
        if request.user.is_anonymous:
            raise Http404(_("Unknown user or not authorized to access venueless."))
        speaker = request.event.speakers.filter(user=request.user).first()
        if not speaker:
            raise PermissionDenied

        venueless_settings = VenuelessSettings.for_event(request.event)
        if not venueless_settings or not venueless_settings.secret:
            raise Http404
        if not venueless_settings.can_join:
            raise PermissionDenied

        talks = request.event.talks.filter(speakers=speaker).distinct()
        iat = dt.datetime.now(tz=dt.UTC)
        exp = iat + dt.timedelta(days=30)
        profile = {
            "display_name": speaker.get_display_name(),
            "fields": {"pretalx_id": speaker.code},
        }
        if speaker.avatar_url:
            profile["profile_picture"] = speaker.avatar_url

        payload = {
            "iss": venueless_settings.issuer,
            "aud": venueless_settings.audience,
            "exp": exp,
            "iat": iat,
            "uid": speaker.code,
            "profile": profile,
            "traits": list(
                {f"pretalx-event-{request.event.slug}"}
                | {f"pretalx-session-{submission.code}" for submission in talks}
            ),
        }
        token = jwt.encode(payload, venueless_settings.secret, algorithm="HS256")
        speaker.has_arrived = True
        speaker.save(update_fields=["has_arrived"])

        return redirect(
            f"{venueless_settings.join_url}/#token={token}".replace("//#", "/#")
        )
