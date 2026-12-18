"""Small layout fixes from the #588 UI pass (verified in a browser at 375 px and desktop)."""
import inspect

from src.ui import browse_sets, bulk_add, scan


def test_bulk_add_panes_stack_on_phones_and_sit_side_by_side_on_desktop():
    assert 'flex-col' in bulk_add.BULK_ADD_PANES_CLASSES
    assert 'lg:flex-row' in bulk_add.BULK_ADD_PANES_CLASSES
    assert 'lg:h-[calc(100vh-140px)]' in bulk_add.BULK_ADD_PANES_CLASSES
    assert 'w-full lg:w-1/2' in bulk_add.BULK_ADD_PANE_CLASSES
    assert inspect.getsource(bulk_add).count('ui.column().classes(BULK_ADD_PANE_CLASSES)') == 2


def test_scan_default_language_and_condition_are_wide_enough_to_read():
    source = inspect.getsource(scan)
    assert "save_ui_state({'scan_default_lang': e.value})]).props('dense options-dense borderless').classes('w-20')" in source
    assert "save_ui_state({'scan_default_cond': e.value})]).props('dense options-dense borderless').classes('w-36')" in source


def test_browse_sets_card_count_filter_is_full_width_on_phones():
    source = inspect.getsource(browse_sets)
    assert "ui.column().classes('gap-1 w-full md:w-1/3')" in source


def test_browse_sets_release_date_slider_has_room_on_phones():
    """R1-01: the two date inputs were w-28, leaving the slider 71 px at 375 px."""
    source = inspect.getsource(browse_sets)
    assert "date_min_input = ui.input(placeholder='YYYY-MM').classes('w-16 md:w-28')" in source
    assert "date_max_input = ui.input(placeholder='YYYY-MM').classes('w-16 md:w-28')" in source


def test_bulk_add_pane_headers_wrap_instead_of_scrolling_sideways():
    """R1-02: the headers needed 577/677 px in a ~310 px pane."""
    assert 'flex-wrap' in bulk_add.BULK_ADD_PANE_HEADER_CLASSES
    assert 'flex-nowrap' not in bulk_add.BULK_ADD_PANE_HEADER_CLASSES
    assert 'overflow-x-auto' not in bulk_add.BULK_ADD_PANE_HEADER_CLASSES
    assert bulk_add.BULK_ADD_PANE_TOOLS_CLASSES == 'items-center gap-1 flex-wrap'
    assert bulk_add.BULK_ADD_SEARCH_CLASSES.startswith('w-full ')
    source = inspect.getsource(bulk_add)
    assert source.count('ui.row().classes(BULK_ADD_PANE_HEADER_CLASSES)') == 2
    assert source.count('ui.row().classes(BULK_ADD_PANE_TOOLS_CLASSES)') == 2
    assert source.count('.classes(BULK_ADD_SEARCH_CLASSES)') == 2


def test_scan_recent_scans_toolbar_wraps_and_remove_all_stays_on_one_line():
    """R1-03: cramped at 1024 px with REMOVE ALL broken over two lines."""
    source = inspect.getsource(scan.ScanPage.render_recent_scans_header.func) if hasattr(scan, 'ScanPage') else inspect.getsource(scan)
    assert "border-b border-white/10 items-center justify-between gap-2 flex-wrap')" in source
    assert ".classes('font-bold whitespace-nowrap')" in source
