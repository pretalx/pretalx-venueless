import datetime as dt
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
import urllib3
from django.test import RequestFactory
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled

from pretalx.cfp.signals import html_above_profile_page, html_above_submission_list
from pretalx.event.domain.event import copy_event_data, initialise_event
from pretalx.event.domain.plugins import disable_plugin, enable_plugin
from pretalx.event.models import Event
from pretalx.person.models.picture import ProfilePicture
from pretalx.schedule.signals import schedule_release

from pretalx_venueless.forms import VenuelessSettingsForm
from pretalx_venueless.models import VenuelessSettings
from pretalx_venueless.venueless import push_to_venueless
from pretalx_venueless.views import check

SETTINGS_URL_NAME = "plugins:pretalx_venueless:settings"
CHECK_URL_NAME = "plugins:pretalx_venueless:check"
JOIN_URL_NAME = "plugins:pretalx_venueless:join"


@pytest.mark.django_db
def test_orga_can_access_settings(orga_client, event):
    response = orga_client.get(
        reverse(SETTINGS_URL_NAME, kwargs={"event": event.slug}), follow=True
    )
    assert response.status_code == 200


@pytest.mark.django_db
def test_orga_settings_show_last_push(orga_client, event):
    VenuelessSettings.objects.create(event=event, last_push=now() - timedelta(days=1))
    response = orga_client.get(reverse(SETTINGS_URL_NAME, kwargs={"event": event.slug}))
    assert response.status_code == 200
    assert "Data was last pushed on" in response.content.decode()


@pytest.mark.django_db
def test_orga_can_save_settings(orga_client, event):
    url = reverse(SETTINGS_URL_NAME, kwargs={"event": event.slug})
    with patch("pretalx_venueless.views.push_to_venueless") as mock_push:
        mock_push.return_value = MagicMock(status=200)
        response = orga_client.post(
            url,
            {"url": "https://venueless.example.com/", "token": "test-token"},
            follow=True,
        )
    assert response.status_code == 200
    with scope(event=event):
        settings = VenuelessSettings.objects.get(event=event)
        log = event.logged_actions().get(
            action_type="pretalx_venueless.settings.changed"
        )
        assert log.display
    assert settings.url == "https://venueless.example.com/"
    assert settings.token == "test-token"

    with patch("pretalx_venueless.views.push_to_venueless") as mock_push:
        mock_push.return_value = MagicMock(status=200)
        orga_client.post(
            url, {"url": "https://venueless.example.com/", "token": "test-token"}
        )
    with scope(event=event):
        assert (
            event.logged_actions()
            .filter(action_type="pretalx_venueless.settings.changed")
            .count()
            == 1
        )


@pytest.mark.django_db
def test_orga_can_save_settings_with_join_link(orga_client, event):
    url = reverse(SETTINGS_URL_NAME, kwargs={"event": event.slug})
    with patch("pretalx_venueless.views.push_to_venueless") as mock_push:
        mock_push.return_value = MagicMock(status=200)
        response = orga_client.post(
            url,
            {
                "url": "https://venueless.example.com/",
                "token": "test-token",
                "show_join_link": True,
                "join_url": "https://venueless.example.com/join",
                "secret": "secret-key",
                "issuer": "my-issuer",
                "audience": "my-audience",
            },
            follow=True,
        )
    assert response.status_code == 200
    with scope(event=event):
        settings = VenuelessSettings.objects.get(event=event)
    assert settings.show_join_link is True
    assert settings.secret == "secret-key"


@pytest.mark.django_db
def test_orga_save_join_link_without_required_fields(orga_client, event):
    url = reverse(SETTINGS_URL_NAME, kwargs={"event": event.slug})
    with patch("pretalx_venueless.views.push_to_venueless") as mock_push:
        mock_push.return_value.raise_for_status.return_value = None
        response = orga_client.post(
            url,
            {
                "url": "https://venueless.example.com/",
                "token": "test-token",
                "show_join_link": True,
            },
        )
    assert response.status_code == 200
    assert response.context["form"].errors


@pytest.mark.django_db
def test_orga_save_with_push_error(orga_client, event):
    url = reverse(SETTINGS_URL_NAME, kwargs={"event": event.slug})
    with patch("pretalx_venueless.views.push_to_venueless") as mock_push:
        mock_push.side_effect = urllib3.exceptions.HTTPError("Connection failed")
        response = orga_client.post(
            url,
            {"url": "https://venueless.example.com/", "token": "test-token"},
            follow=True,
        )
    assert response.status_code == 200


@pytest.mark.django_db
def test_orga_save_honours_safe_return_url(orga_client, event):
    url = reverse(SETTINGS_URL_NAME, kwargs={"event": event.slug})
    safe_return_url = f"/orga/event/{event.slug}/settings/"
    with patch("pretalx_venueless.views.push_to_venueless") as mock_push:
        mock_push.return_value = MagicMock(status=200)
        response = orga_client.post(
            url,
            {
                "url": "https://venueless.example.com/",
                "token": "test-token",
                "return_url": safe_return_url,
            },
        )
    assert response.status_code == 302
    assert response.url == safe_return_url


@pytest.mark.django_db
def test_orga_save_rejects_external_return_url(orga_client, event):
    """Open-redirect guard: an off-site return_url must not be honoured; we
    fall back to the settings page instead."""
    url = reverse(SETTINGS_URL_NAME, kwargs={"event": event.slug})
    with patch("pretalx_venueless.views.push_to_venueless") as mock_push:
        mock_push.return_value = MagicMock(status=200)
        response = orga_client.post(
            url,
            {
                "url": "https://venueless.example.com/",
                "token": "test-token",
                "return_url": "https://evil.example/phishing-login",
            },
        )
    assert response.status_code == 302
    assert response.url == url


@pytest.mark.django_db
def test_orga_settings_with_token_in_get(orga_client, event):
    url = reverse(SETTINGS_URL_NAME, kwargs={"event": event.slug})
    response = orga_client.get(
        url
        + "?token=initial-token&url=https://v.example.com/&returnUrl=https://v.example.com/admin"
    )
    assert response.status_code == 200
    assert response.context["connect_in_progress"]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("user_fixture", "expected"),
    ((None, 302), ("outsider_user", 404), ("review_user", 404)),
)
def test_settings_rejects_unauthorised_users(
    client, event, request, user_fixture, expected
):
    if user_fixture:
        client.force_login(request.getfixturevalue(user_fixture))
    url = reverse(SETTINGS_URL_NAME, kwargs={"event": event.slug})
    with patch("pretalx_venueless.views.push_to_venueless") as mock_push:
        get_response = client.get(url)
        post_response = client.post(
            url, {"url": "https://venueless.example.com/", "token": "test-token"}
        )
    assert get_response.status_code == expected
    assert post_response.status_code == expected
    if expected == 302:
        assert "/login/" in get_response.url
    mock_push.assert_not_called()
    with scope(event=event):
        assert not VenuelessSettings.objects.filter(
            event=event, token="test-token"
        ).exists()


@pytest.mark.django_db
def test_check_endpoint_returns_200_for_enabled_plugin(client, event):
    response = client.get(reverse(CHECK_URL_NAME, kwargs={"event": event.slug}))
    assert response.status_code == 200
    assert response.headers["Access-Control-Allow-Origin"] == "*"


@pytest.mark.django_db
def test_check_endpoint_returns_404_for_missing_event(client):
    response = client.get(reverse(CHECK_URL_NAME, kwargs={"event": "nonexistent"}))
    assert response.status_code == 404


@pytest.mark.django_db
def test_navbar_signal_for_orga(orga_client, event):
    url = reverse(SETTINGS_URL_NAME, kwargs={"event": event.slug})
    response = orga_client.get(url)
    assert response.status_code == 200


@pytest.mark.django_db
def test_can_join_property(event):
    settings = VenuelessSettings.objects.create(
        event=event,
        show_join_link=True,
        secret="s",
        issuer="i",
        audience="a",
        join_url="https://v.example.com/join",
    )
    assert settings.can_join is True


@pytest.mark.django_db
def test_can_join_property_with_future_start(event):
    settings = VenuelessSettings.objects.create(
        event=event,
        show_join_link=True,
        join_start=now() + timedelta(days=1),
        secret="s",
        issuer="i",
        audience="a",
        join_url="https://v.example.com/join",
    )
    assert settings.can_join is False


@pytest.mark.django_db
def test_can_join_property_disabled(event):
    settings = VenuelessSettings.objects.create(event=event, show_join_link=False)
    assert settings.can_join is False


@pytest.mark.django_db
def test_push_to_venueless_success(event):
    VenuelessSettings.objects.create(
        event=event, token="test-token", url="https://venueless.example.com/"
    )
    with (
        patch("pretalx_venueless.venueless.urllib3.request") as mock_request,
        scope(event=event),
    ):
        mock_request.return_value.status = 200
        response = push_to_venueless(event)
    assert response.status == 200
    mock_request.assert_called_once()


@pytest.mark.django_db
def test_push_to_venueless_with_explicit_settings(event):
    settings = VenuelessSettings.objects.create(
        event=event, token="test-token", url="https://venueless.example.com/"
    )
    with patch("pretalx_venueless.venueless.urllib3.request") as mock_request:
        mock_request.return_value.status = 200
        response = push_to_venueless(event, settings)
    assert response.status == 200
    settings.refresh_from_db()
    assert settings.last_push is not None


@pytest.mark.django_db
def test_push_to_venueless_failure(event):
    VenuelessSettings.objects.create(
        event=event, token="test-token", url="https://venueless.example.com/"
    )
    with (
        patch("pretalx_venueless.venueless.urllib3.request") as mock_request,
        scope(event=event),
    ):
        mock_request.return_value.status = 500
        response = push_to_venueless(event)
        assert VenuelessSettings.for_event(event).last_push is None
    assert response.status == 500


@pytest.mark.django_db
def test_schedule_release_signal(event):
    settings = VenuelessSettings.objects.create(
        event=event, token="test-token", url="https://venueless.example.com/"
    )
    with (
        patch("pretalx_venueless.signals.push_to_venueless") as mock_push,
        scope(event=event),
    ):
        schedule_release.send(sender=event, schedule=None, user=None)
    mock_push.assert_called_once_with(event, settings)


@pytest.mark.django_db
def test_schedule_release_signal_without_settings(event):
    with (
        patch("pretalx_venueless.signals.push_to_venueless") as mock_push,
        scope(event=event),
    ):
        schedule_release.send(sender=event, schedule=None, user=None)
    mock_push.assert_not_called()


@pytest.mark.django_db
def test_schedule_release_signal_without_url(event):
    VenuelessSettings.objects.create(event=event)
    with (
        patch("pretalx_venueless.signals.push_to_venueless") as mock_push,
        scope(event=event),
    ):
        schedule_release.send(sender=event, schedule=None, user=None)
    mock_push.assert_not_called()


@pytest.mark.django_db
def test_join_link_not_shown_for_anonymous(event, client, venueless_settings):
    results = html_above_profile_page.send(
        sender=event, request=client.get("/").wsgi_request
    )
    html_results = [r for _, r in results if r]
    assert not html_results


@pytest.mark.django_db
def test_join_endpoint_requires_auth(client, event):
    response = client.post(reverse(JOIN_URL_NAME, kwargs={"event": event.slug}))
    assert response.status_code == 404


@pytest.mark.django_db
def test_join_endpoint_requires_speaker(orga_client, event, venueless_settings):
    response = orga_client.post(reverse(JOIN_URL_NAME, kwargs={"event": event.slug}))
    assert response.status_code == 403


@pytest.mark.django_db
def test_check_endpoint_disabled_plugin(client, event):
    disable_plugin(event, "pretalx_venueless")
    event.save()
    response = client.get(reverse(CHECK_URL_NAME, kwargs={"event": event.slug}))
    assert response.status_code == 404
    enable_plugin(event, "pretalx_venueless")
    event.save()


@pytest.mark.django_db
def test_check_view_unknown_event_returns_404():
    request = RequestFactory().get("/")
    response = check(request, "does-not-exist")
    assert response.status_code == 404
    assert response.headers["Access-Control-Allow-Origin"] == "*"


@pytest.mark.django_db
def test_form_requires_event():
    with pytest.raises(ValueError, match="Missing event"):
        VenuelessSettingsForm(event=None)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("data", "expected"),
    (
        (b'"server error"', "server error"),
        (b"", "HTTP 500"),
        (b'"' + b"x" * 200 + b'"', "HTTP 500"),
    ),
)
def test_orga_save_with_push_error_response(orga_client, event, data, expected):
    url = reverse(SETTINGS_URL_NAME, kwargs={"event": event.slug})
    with patch("pretalx_venueless.views.push_to_venueless") as mock_push:
        mock_push.return_value = MagicMock(status=500, data=data)
        response = orga_client.post(
            url,
            {"url": "https://venueless.example.com/", "token": "test-token"},
            follow=True,
        )
    assert response.status_code == 200
    messages = list(response.context["messages"])
    assert any(expected in str(m) for m in messages)


@pytest.mark.django_db
def test_submission_page_join_link_rendered(
    released_speaker_client, event, venueless_settings
):
    request = released_speaker_client.get("/").wsgi_request
    with scope(event=event):
        results = html_above_submission_list.send(sender=event, request=request)
    html_results = [r for _, r in results if r]
    assert html_results
    assert any("venueless" in r.lower() for r in html_results)


@pytest.mark.django_db
def test_submission_page_join_link_without_settings(released_speaker_client, event):
    request = released_speaker_client.get("/").wsgi_request
    with scope(event=event):
        results = html_above_submission_list.send(sender=event, request=request)
    assert not [r for _, r in results if r]


@pytest.mark.django_db
def test_speaker_can_join(released_speaker_client, event, venueless_settings):
    response = released_speaker_client.post(
        reverse(JOIN_URL_NAME, kwargs={"event": event.slug})
    )
    assert response.status_code == 302
    assert response.url.startswith("https://venueless.example.com/join/#token=")


@pytest.mark.django_db
def test_speaker_can_join_with_avatar(
    released_speaker, released_speaker_client, event, venueless_settings
):
    with scopes_disabled():
        picture = ProfilePicture.objects.create(
            user=released_speaker.user, avatar="avatars/test.png"
        )
        released_speaker.profile_picture = picture
        released_speaker.save()
    response = released_speaker_client.post(
        reverse(JOIN_URL_NAME, kwargs={"event": event.slug})
    )
    assert response.status_code == 302


@pytest.mark.django_db
def test_speaker_can_join_after_join_start(
    released_speaker_client, event, venueless_settings
):
    venueless_settings.join_start = now() - timedelta(days=1)
    venueless_settings.save()
    response = released_speaker_client.post(
        reverse(JOIN_URL_NAME, kwargs={"event": event.slug})
    )
    assert response.status_code == 302


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("changes", "expected"),
    (
        ({"join_start": now() + timedelta(days=1)}, 403),
        ({"show_join_link": False}, 403),
        ({"secret": None}, 404),
        (None, 404),
    ),
)
def test_speaker_join_rejected(
    released_speaker_client, event, venueless_settings, changes, expected
):
    if changes is None:
        venueless_settings.delete()
    else:
        for key, value in changes.items():
            setattr(venueless_settings, key, value)
        venueless_settings.save()
    response = released_speaker_client.post(
        reverse(JOIN_URL_NAME, kwargs={"event": event.slug})
    )
    assert response.status_code == expected


def _copied_event(event, plugin):
    with scopes_disabled():
        new_event = Event.objects.create(
            name="Copied event",
            slug="copied",
            email="orga@orga.org",
            date_from=event.date_from + dt.timedelta(days=7),
            date_to=event.date_to + dt.timedelta(days=7),
            organiser=event.organiser,
        )
        initialise_event(new_event)
        enable_plugin(new_event, plugin)
        copy_event_data(event=new_event, source=event)
    return new_event


@pytest.mark.django_db
@pytest.mark.parametrize("with_join_start", (True, False))
def test_event_copy_copies_join_settings_only(
    event, venueless_settings, with_join_start
):
    venueless_settings.join_text = "Welcome"
    venueless_settings.join_start = now() if with_join_start else None
    venueless_settings.last_push = now()
    venueless_settings.save()
    new_event = _copied_event(event, "pretalx_venueless")
    with scope(event=new_event):
        new_settings = VenuelessSettings.objects.get(event=new_event)
    assert new_settings.show_join_link is True
    assert str(new_settings.join_text) == "Welcome"
    if with_join_start:
        assert new_settings.join_start == venueless_settings.join_start + dt.timedelta(
            days=7
        )
    else:
        assert new_settings.join_start is None
    for field in ("token", "url", "secret", "issuer", "audience", "join_url"):
        assert getattr(new_settings, field) is None
    assert new_settings.last_push is None
    with scope(event=event):
        assert VenuelessSettings.objects.filter(event=event).exists()


@pytest.mark.django_db
def test_event_copy_without_settings(event):
    new_event = _copied_event(event, "pretalx_venueless")
    with scope(event=new_event):
        assert not VenuelessSettings.objects.filter(event=new_event).exists()
