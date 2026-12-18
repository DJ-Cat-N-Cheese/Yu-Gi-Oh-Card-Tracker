"""A read-only value with a Copy button that works in every browser.

Browsers only allow clipboard writes inside the user's click. A server-side
NiceGUI handler runs after a websocket round trip, which is outside the click:
Chromium then rejects ``navigator.clipboard`` and Safari/iOS reject both
clipboard APIs. So the copy runs entirely in a client-side click handler, and
only the outcome (``"copied"`` / ``"manual"``, never the value) is sent to the
server for the notification.

Order inside the click:
1. Select the field's text (iOS needs ``readOnly`` lifted briefly to select it),
   so the value is ready to copy by hand if everything else fails.
2. ``document.execCommand('copy')`` with a one-shot ``copy`` listener that puts
   the exact value on the clipboard. It is synchronous, works on plain-HTTP LAN
   addresses where ``navigator.clipboard`` does not exist, and counts as copied
   only if the listener actually ran.
3. Otherwise ``navigator.clipboard.writeText`` when available (called inside the
   click; secure contexts only).
4. Otherwise report ``"manual"``: the text stays selected for Ctrl+C / Cmd+C or
   the iOS Copy menu.
"""

from __future__ import annotations

from nicegui import events, ui

COPIED = 'copied'
MANUAL = 'manual'


def _find_input_js(element_id: int) -> str:
    # NiceGUI puts the element id on the native <input> for ui.input; fall back to a nested input.
    return (
        f'const element = getHtmlElement({element_id});'
        "const input = element && (element.tagName === 'INPUT' ? element : element.querySelector('input'));"
    )


def select_all_js(element_id: int) -> str:
    """Client-side handler that selects the whole value (one tap on iOS)."""
    return (
        '() => {'
        + _find_input_js(element_id)
        + 'if (!input) return;'
        'const readOnly = input.readOnly; input.readOnly = false;'
        'input.focus(); input.setSelectionRange(0, input.value.length);'
        'input.readOnly = readOnly;'
        '}'
    )


def copy_click_js(element_id: int) -> str:
    """Client-side click handler: copies synchronously and emits only the outcome."""
    return (
        '() => {'
        + _find_input_js(element_id)
        + 'if (!input || !input.value) { emit("' + MANUAL + '"); return; }'
        'const text = input.value;'
        'const readOnly = input.readOnly; input.readOnly = false;'
        'input.focus(); input.setSelectionRange(0, text.length);'
        'input.readOnly = readOnly;'
        'let written = false;'
        'const onCopy = (event) => {'
        "  event.clipboardData.setData('text/plain', text); event.preventDefault(); written = true;"
        '};'
        "document.addEventListener('copy', onCopy, true);"
        "try { document.execCommand('copy'); } catch (error) {}"
        "finally { document.removeEventListener('copy', onCopy, true); }"
        'if (written) { emit("' + COPIED + '"); return; }'
        'if (navigator.clipboard && window.isSecureContext) {'
        '  navigator.clipboard.writeText(text).then(() => emit("' + COPIED + '"), () => emit("' + MANUAL + '"));'
        '  return;'
        '}'
        'emit("' + MANUAL + '");'
        '}'
    )


def copy_field(
    label: str,
    value: str,
    *,
    copied_message: str = 'Copied to clipboard.',
    manual_message: str = 'This browser blocked copying. The text is selected: copy it with Ctrl+C / Cmd+C or the Copy menu.',
) -> tuple[ui.input, ui.button]:
    """Render a read-only field plus a clearly visible Copy button.

    The value is rendered once into the field; the server only receives the
    copy outcome. Returns ``(field, button)``.
    """
    with ui.column().classes('w-full gap-1'):
        with ui.row().classes('w-full items-center gap-2 no-wrap'):
            # inputmode=none: iOS shows no keyboard while the handlers briefly lift readOnly to select.
            field = ui.input(label, value=value).props(
                'outlined readonly inputmode=none autocomplete=off autocorrect=off autocapitalize=off spellcheck=false'
            ).classes('grow font-mono')
            select_handler = select_all_js(field.id)
            field.on('focus', js_handler=select_handler)
            field.on('click', js_handler=select_handler)

            def handle_result(event: events.GenericEventArguments) -> None:
                copied = event.args == COPIED
                if copied:
                    ui.notify(copied_message, type='positive')
                else:
                    ui.notify(manual_message, type='warning', timeout=8000)

            button = ui.button('Copy', icon='content_copy').props(
                'unelevated color=secondary aria-label="Copy to clipboard"'
            )
            button.on('click', handle_result, js_handler=copy_click_js(field.id))
        ui.label('Tap or click the field to select all of it.').classes('text-caption text-grey-5')
    return field, button
