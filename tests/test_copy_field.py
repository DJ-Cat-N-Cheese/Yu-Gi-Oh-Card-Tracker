import re
from unittest.mock import patch

import pytest
from nicegui import Client, ui
from nicegui.events import GenericEventArguments
from nicegui.page import page

from src.ui.components import copy_field as module
from src.ui.components.copy_field import COPIED, MANUAL, copy_click_js, copy_field, select_all_js

SECRET = 'oyk_test_value-not-a-real-key'


def _build(**kwargs):
    with Client(page('')):
        return copy_field('API key', SECRET, **kwargs)


def _listeners(element, event_type):
    return [listener for listener in element._event_listeners.values() if listener.type == event_type]


def test_copy_runs_in_a_client_side_click_handler():
    field, button = _build()
    (click,) = _listeners(button, 'click')
    # The copy happens in the browser inside the click; no server round trip first.
    assert click.js_handler == copy_click_js(field.id)
    assert "execCommand('copy')" in click.js_handler
    assert click.handler is not None  # only to show the outcome notification


def test_click_handler_sends_only_the_outcome_never_the_value():
    js = copy_click_js(7)
    assert set(re.findall(r'emit\(([^)]*)\)', js)) == {f'"{COPIED}"', f'"{MANUAL}"'}
    assert SECRET not in js


def test_copy_is_synchronous_first_and_verified_by_a_copy_listener():
    js = copy_click_js(7)
    exec_at = js.index("execCommand('copy')")
    assert js.index("addEventListener('copy'") < exec_at
    assert "event.clipboardData.setData('text/plain', text)" in js
    assert 'if (written)' in js  # success only when the listener put the text on the clipboard
    # navigator.clipboard is only a second attempt and only in secure contexts (absent on plain-HTTP LAN).
    assert js.index('navigator.clipboard && window.isSecureContext') > exec_at
    assert 'await' not in js and 'async' not in js


def test_field_is_read_only_and_selects_all_on_focus_and_tap():
    field, _ = _build()
    assert 'readonly' in field.props
    # R1-01: no iOS keyboard when the handlers focus the field to select it.
    assert field.props.get('inputmode') == 'none'
    assert field.props.get('autocomplete') == 'off' and field.props.get('spellcheck') == 'false'
    assert field.value == SECRET
    for event_type in ('focus', 'click'):
        (listener,) = _listeners(field, event_type)
        assert listener.js_handler == select_all_js(field.id)
    assert 'input.readOnly = false' in select_all_js(1)  # iOS cannot select read-only inputs otherwise


def test_copy_button_is_filled_and_labelled():
    _, button = _build()
    assert button.props.get('color') == 'secondary'
    assert 'unelevated' in button.props and 'flat' not in button.props
    assert button.props.get('aria-label') == 'Copy to clipboard'


@pytest.mark.parametrize(('outcome', 'kind'), [(COPIED, 'positive'), (MANUAL, 'warning')])
def test_outcome_notification(outcome, kind):
    _, button = _build()
    (click,) = _listeners(button, 'click')
    with patch.object(module.ui, 'notify') as notify:
        click.handler(GenericEventArguments(sender=button, client=button.client, args=outcome))
    assert notify.call_args.kwargs['type'] == kind
