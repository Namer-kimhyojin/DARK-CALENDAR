# -*- coding: utf-8 -*-
"""Task event interaction handlers mixin."""

import logging

from PyQt6.QtCore import QDate, Qt
from PyQt6.QtWidgets import QApplication, QMessageBox

from calendar_app.application import task_delete_usecases, task_usecases
from calendar_app.infrastructure.db import checklist_repo as db_checklist
from calendar_app.infrastructure.db import directive_repo as db_directive
from calendar_app.infrastructure.db import search_repo as db_search
from calendar_app.infrastructure.db import task_repo as db_task
from calendar_app.infrastructure.google_sync.common import is_gcal_enabled
from calendar_app.infrastructure.google_sync.push_queue import gcal_push_queue
from calendar_app.infrastructure.i18n import t
from calendar_app.presentation.dialogs.color_swatch_widget import ColorSwatchPopup
from calendar_app.presentation.dialogs.confirm_dialogs import question_destructive
from calendar_app.presentation.widgets.ui_components import DraggableTaskButton

logger = logging.getLogger(__name__)


class TaskActionsMixin:
    def _run_worker(self, worker, on_finished=None):
        """DbTaskWorker를 _bg_workers 리스트에 등록하고 시작."""
        from calendar_app.shared.background_worker import (
            DbTaskWorker,  # noqa: F401 (import for type reference)
        )

        if not hasattr(self, "_bg_workers"):
            self._bg_workers = []
        self._bg_workers.append(worker)
        if on_finished:
            worker.task_done.connect(on_finished)
        # deleteLater는 DbTaskWorker.__init__에서 QThread.finished에 이미 연결됨
        worker.task_done.connect(
            lambda: self._bg_workers.remove(worker) if worker in self._bg_workers else None
        )
        worker.start()

    def _select_google_palette_color(self, current_color=None):
        result = ColorSwatchPopup.pick(self, current_color)
        # None = cancelled, "" = clear, "#xxxxxx" = chosen color
        if result is None:
            return None
        return result or None  # convert "" → None so callers treat it as "no color"

    def update_task_selection_status(self):
        if not hasattr(self, "selection_status_lbl"):
            return

        count = (len(self.selected_task_ids) if hasattr(self, "selected_task_ids") else 0) + (
            len(self.selected_directive_ids) if hasattr(self, "selected_directive_ids") else 0
        )
        from PyQt6.QtGui import QFont as _QFont
        from PyQt6.QtWidgets import QApplication as _QApp

        from calendar_app.presentation.calendar.month_renderer import _calendar_toolbar_style_bundle
        from calendar_app.presentation.theme.ui_tokens import get_ui_shape_tokens
        from calendar_app.shared.typography import get_typography_scale
        from calendar_app.shared.ui_tokens import get_ui_tokens

        settings = getattr(self, "settings", None)
        tokens = get_ui_tokens(settings=settings)
        shape = get_ui_shape_tokens(settings=settings)
        # Building the whole toolbar style bundle took ~10 ms per Ctrl+click.
        # The label style only changes with the theme, so it is reused while
        # the resolved tokens stay the same (a system theme switch still repaints).
        style_key = (tuple(sorted(tokens.items())), tuple(sorted(shape.items())))
        cached = getattr(self, "_selection_label_style_cache", None)
        if cached and cached[0] == style_key:
            style = cached[1]
        else:
            style = _calendar_toolbar_style_bundle(tokens=tokens, shape=shape)["selection_label"]
            style += f" color: {tokens['text_primary']};"
            self._selection_label_style_cache = (style_key, style)
        lbl_font = _QFont(_QApp.instance().font())
        lbl_font.setPointSizeF(get_typography_scale(settings).caption_pt)
        lbl_font.setBold(count > 0)
        self.selection_status_lbl.setFont(lbl_font)

        if count <= 0:
            text = t("panel.multiselect_guide")
        else:
            text = t("panel.n_selected", n=count)

        self.selection_status_lbl.setText(text)
        if self.selection_status_lbl.styleSheet() != style:
            self.selection_status_lbl.setStyleSheet(style)

        from calendar_app.presentation.calendar.selection_bar import sync_selection_bar

        sync_selection_bar(self, count)

    def handle_task_added(self, task_data):
        # routine(일반업무)는 GCal 동기화 대상 아님 — schedule만 push
        _is_schedule = (task_data or {}).get("type", "schedule") != "routine"
        if task_data and _is_schedule and hasattr(self, "wake_calendar_sync"):
            self.wake_calendar_sync()
        if task_data and _is_schedule and self.settings.value("gcal_enabled", "true") == "true":
            gcal_push_queue.enqueue(self, task_data, create_if_missing=True)
        self.schedule_panel_refresh(left=True, center=True, right=True)

    def handle_task_status_changed(self, task_id, status):
        """일정 상태 변경(완료/미완료)."""
        if task_usecases.update_task_status(db_task, task_id, status):
            self._refresh_panels_listing_task(task_id)
            return True
        return False

    def _refresh_panels_listing_task(self, task_id):
        """Refresh only the panels whose queries can list this task.

        Left and center list schedules and Google remote-mirror rows
        (get_schedule_tasks_overlapping_range_with_progress); the right panel lists
        routines (get_tasks_by_type_with_progress("routine")) and directives.
        """
        try:
            task = db_task.get_unified_task(task_id) or {}
        except Exception:
            logger.exception("Failed to read task %s for a panel refresh", task_id)
            task = {}
        task_type = str(task.get("type") or "")
        remote_mirror = str(task.get("gcal_sync_mode") or "") == "remote_mirror" and bool(
            str(task.get("gcal_event_id") or "").strip()
        )
        schedule_panels = task_type == "schedule" or remote_mirror
        routine_panel = task_type == "routine"
        if not (schedule_panels or routine_panel):
            self._refresh_all_panels()
            return
        self.schedule_panel_refresh(
            left=schedule_panels, center=schedule_panels, right=routine_panel
        )

    def handle_task_priority_changed(self, task_id, priority):
        """일정/일반업무 중요도 변경."""
        if task_usecases.update_task_priority(db_task, task_id, priority):
            self._refresh_all_panels()

    def handle_task_clicked(self, task_id, _modifiers=None):
        """Handle task click selection (Ctrl/Shift support)."""
        modifiers = _modifiers if _modifiers is not None else QApplication.keyboardModifiers()

        if modifiers & Qt.KeyboardModifier.ControlModifier:
            if task_id in self.selected_task_ids:
                self.selected_task_ids.remove(task_id)
            else:
                self.selected_task_ids.add(task_id)
        elif modifiers & Qt.KeyboardModifier.ShiftModifier:
            self.selected_task_ids.add(task_id)
        else:
            if not (task_id in self.selected_task_ids and len(self.selected_task_ids) > 1):
                self.selected_task_ids = {task_id}

        self._last_clicked_task_id = task_id
        self._update_selection_visuals()

    def _update_selection_visuals(self):
        """현재 화면의 일정 버튼 선택 상태를 갱신."""
        find_children = getattr(self, "findChildren", None)
        if callable(find_children):
            for btn in find_children(DraggableTaskButton):
                btn.set_selected(btn.task_id in self.selected_task_ids)
            from calendar_app.presentation.calendar.week_time_grid import WeekTimeGrid

            for grid in find_children(WeekTimeGrid):
                grid.set_multi_selection(self.selected_task_ids)
        try:
            from calendar_app.presentation.panels.side_panel_renderer import (
                _refresh_panel_selection_visuals,
            )

            _refresh_panel_selection_visuals(self)
        except Exception:
            logger.exception("패널 선택 시각 갱신 실패")
        self.update_task_selection_status()

    def handle_cell_click(self, pack):
        """날짜 셀 클릭(날짜 선택)."""
        from calendar_app.presentation.panels.side_panel_renderer import left_panel_mode

        date = pack[0] if isinstance(pack, tuple) else pack
        previous_date = getattr(self, "_last_clicked_date", None)
        self._last_clicked_date = date
        self.selected_task_ids.clear()
        if hasattr(self, "selected_directive_ids"):
            self.selected_directive_ids.clear()
        center = not self._update_month_day_highlight(previous_date, date)
        # Clear the selection in place on every view; the render signature no
        # longer carries the selection, so a skipped re-render must not leave
        # buttons or panel cards looking selected.
        self._update_selection_visuals()
        left = left_panel_mode(self) == "selected"
        if left or center:
            self.schedule_panel_refresh(left=left, center=center)

    def _update_month_day_highlight(self, previous_date, date):
        if getattr(self, "view_mode_state", None) != "monthly" or not isinstance(date, QDate):
            return False
        cells = getattr(self, "_calendar_cells_by_date", {})
        target = cells.get(date.toString("yyyy-MM-dd"))
        if target is None:
            return False
        previous = (
            cells.get(previous_date.toString("yyyy-MM-dd"))
            if isinstance(previous_date, QDate) and previous_date != date
            else None
        )
        try:
            for cell, selected in ((previous, False), (target, True)):
                if cell is not None and bool(cell.property("selected_date")) != selected:
                    cell.setProperty("selected_date", selected)
                    cell.style().unpolish(cell)
                    cell.style().polish(cell)
                    cell.update()
        except RuntimeError:
            return False
        return True

    def show_month_day_agenda(self, date):
        from calendar_app.presentation.panels.side_panel_renderer import set_left_panel_mode

        self.handle_cell_click(date)
        set_left_panel_mode(self, "selected")
        self.left_dock.show()
        self.left_dock.raise_()
        self.sync_panel_menu_state()

    def handle_cell_shift_click(self, pack):
        """Shift+클릭으로 날짜 범위 선택 후 일정 추가."""
        end_d = pack[0] if isinstance(pack, tuple) else pack
        start_d = self._last_clicked_date if self._last_clicked_date else end_d
        self._open_cell_range_dialog(start_d, end_d)

    def handle_cell_drag_range(self, pack):
        """빈 날짜 셀 드래그 범위를 종일 일정 등록 창으로 전달."""
        if not isinstance(pack, tuple) or len(pack) < 2:
            return
        self._open_cell_range_dialog(pack[0], pack[1])

    def _open_cell_range_dialog(self, start_d, end_d):
        from calendar_app.presentation.panels.side_panel_renderer import left_panel_mode

        if start_d > end_d:
            start_d, end_d = end_d, start_d

        previous_date = getattr(self, "_last_clicked_date", None)
        self._last_clicked_date = end_d
        # Move the selected-day outline in place when the month grid allows it,
        # so the range highlight below is not wiped by a calendar rebuild.
        center = not self._update_month_day_highlight(previous_date, end_d)
        left = left_panel_mode(self) == "selected"
        refresh = {key: True for key, wanted in (("left", left), ("center", center)) if wanted}
        if refresh:
            self.schedule_panel_refresh(**refresh)

        from calendar_app.presentation.widgets.ui_components import ClickableCell

        # Keep the chosen days highlighted, with their badge, while the create
        # dialog is open; _bind_create_range_preview follows date edits there.
        self._create_range_pinned = (start_d, end_d)
        ClickableCell.show_create_range_preview(self, start_d, end_d)
        try:
            self.open_task_dialog(start_d, None, end_d)
        finally:
            self._create_range_pinned = None
            ClickableCell._clear_create_range_preview_for_app(self)

    def _bind_create_range_preview(self, dialog):
        """Mirror the create dialog's dates on the pinned calendar range."""
        if not getattr(self, "_create_range_pinned", None):
            return
        start_edit = getattr(dialog, "start_date", None)
        end_edit = getattr(dialog, "end_date", None)
        if start_edit is None or end_edit is None or not hasattr(start_edit, "dateChanged"):
            return
        from calendar_app.presentation.widgets.ui_components import ClickableCell

        def _follow(*_args):
            if not getattr(self, "_create_range_pinned", None):
                return
            try:
                start = start_edit.date()
                end = end_edit.date() if end_edit.isVisibleTo(dialog) else start
            except RuntimeError:
                return
            if end < start:
                end = start
            self._create_range_pinned = (start, end)
            ClickableCell.show_create_range_preview(self, start, end)

        start_edit.dateChanged.connect(_follow)
        end_edit.dateChanged.connect(_follow)
        multiple = getattr(dialog, "multiple_days_check", None)
        if multiple is not None and hasattr(multiple, "toggled"):
            multiple.toggled.connect(_follow)

    def handle_task_dropped(self, task_id_list, target_date, target_time, action):
        from calendar_app.presentation import drag_drop_manager as ddm

        try:
            # handle_task_drop returns (changed_count, copied_ids)
            changed, copied_ids = ddm.handle_task_drop(
                self, task_id_list, target_date, target_time, action
            )
            if changed > 0 and hasattr(self, "wake_calendar_sync"):
                self.wake_calendar_sync()

            blocked_readonly_ids = list(getattr(self, "_last_drop_blocked_readonly_ids", []) or [])
            if blocked_readonly_ids and hasattr(self, "show_toast"):
                self.show_toast(
                    t("dialog.task.calendar_read_only", "읽기 전용 캘린더"),
                    t("gcal.errors.forbidden", "해당 캘린더에 대한 수정 권한이 없습니다."),
                )

            failed_ids = list(getattr(self, "_last_drop_failed_ids", []) or [])
            if failed_ids and hasattr(self, "show_toast"):
                self.show_toast(
                    t("dialog.task.save_failed", "저장 실패"),
                    t("dialog.task.save_error_db", "데이터베이스 업데이트에 실패했습니다."),
                )

            # If gcal is enabled, push the changes (updates for move, creates for copy)
            if changed > 0 and is_gcal_enabled(self.settings):
                from calendar_app.infrastructure.db import task_repo as _task_repo

                # Determine which IDs to push to Google Calendar
                # If action is copy, we push the newly created copied_ids
                # If action is move, we push the original task_id_list
                push_ids = (
                    copied_ids if action == "copy" else [int(x) for x in (task_id_list or []) if x]
                )

                for tid in push_ids:
                    # Re-read task from DB to get the latest updated/copied data (e.g. new deadline)
                    task = _task_repo.get_unified_task(tid)
                    if task:
                        gcal_push_queue.enqueue(self, task, create_if_missing=True)

        except Exception:
            logger.exception(
                "Unhandled error in handle_task_dropped task_ids=%s target_date=%s target_time=%s action=%s selected=%s",
                task_id_list,
                target_date,
                target_time,
                action,
                sorted(self.selected_task_ids) if hasattr(self, "selected_task_ids") else [],
            )
            if hasattr(self, "_is_dragging"):
                self._is_dragging = False

    def begin_inline_rename_for_selected_task(self):
        if len(self.selected_task_ids) != 1:
            return False

        target_id = next(iter(self.selected_task_ids))
        for btn in self.center_frame.findChildren(DraggableTaskButton):
            if btn.task_id == target_id and btn.isVisible():
                return btn.begin_inline_rename()
        return False

    def handle_task_rename_requested(self, task_id, new_name):
        task = task_usecases.rename_task(db_task, task_id, new_name)
        if task:
            if hasattr(self, "wake_calendar_sync"):
                self.wake_calendar_sync()
            if self.settings.value("gcal_enabled", "true") == "true":
                gcal_push_queue.enqueue(self, task, create_if_missing=True)

            self.schedule_panel_refresh(left=True, center=True, right=True)

    def auto_assign_color_tags_to_selection(self):
        """Apply auto color tags to the current mixed selection."""
        from PyQt6.QtCore import QSettings

        task_ids = sorted(
            int(v) for v in getattr(self, "selected_task_ids", set()) if str(v).isdigit()
        )
        directive_ids = sorted(
            int(v) for v in getattr(self, "selected_directive_ids", set()) if str(v).isdigit()
        )
        total_targets = len(task_ids) + len(directive_ids)
        if total_targets <= 0:
            return False

        theme = QSettings("kimhyojin", "Dark Calendar").value("theme_color", "#4da6ff")
        auto_colors = task_usecases.auto_assign_theme_colors(theme, total_targets)
        changed_task = False
        changed_directive = False

        for task_id, color_hex in zip(task_ids, auto_colors[: len(task_ids)], strict=False):
            if task_usecases.update_task_bg_color(db_task, task_id, color_hex):
                changed_task = True

        for directive_id, color_hex in zip(
            directive_ids, auto_colors[len(task_ids) :], strict=False
        ):
            if task_usecases.update_directive_bg_color(db_directive, directive_id, color_hex):
                changed_directive = True

        if changed_task:
            self._refresh_all_panels()
        elif changed_directive:
            self.mark_panel_dirty(right=True)
            self.schedule_panel_refresh(right=True)
        return changed_task or changed_directive

    def handle_color_change_requested(self, task_id):
        """일정 배경색 변경."""
        task = db_task.get_unified_task(task_id)
        color_hex = self._select_google_palette_color(task.get("bg_color") if task else None)
        if color_hex and db_task.update_unified_task(task_id, {"bg_color": color_hex}):
            self._refresh_all_panels()

    def handle_color_auto_assign_requested(self, task_id):
        """일정 배경색 자동 부여."""
        from PyQt6.QtCore import QSettings

        selected = getattr(self, "selected_task_ids", set())
        if (
            task_id in selected
            and len(selected) > 1
            and not getattr(self, "selected_directive_ids", set())
        ):
            self.auto_assign_color_tags_to_selection()
            return

        theme = QSettings("kimhyojin", "Dark Calendar").value("theme_color", "#4da6ff")
        auto_color = task_usecases.auto_assign_theme_color(theme)
        if task_usecases.update_task_bg_color(db_task, task_id, auto_color):
            self._refresh_all_panels()

    def handle_color_clear_requested(self, task_id):
        """일정/업무 색상 태그 제거."""
        if task_usecases.update_task_bg_color(db_task, task_id, None):
            self._refresh_all_panels()

    def handle_directive_color_change_requested(self, directive_id):
        """지시/협조사항 색상 태그 변경."""
        color_hex = self._select_google_palette_color()
        if not color_hex:
            return

        try:
            if task_usecases.update_directive_bg_color(db_directive, directive_id, color_hex):
                self.mark_panel_dirty(right=True)
                self.schedule_panel_refresh(right=True)
        except Exception:
            logger.exception("Error updating directive color tag for directive_id=%s", directive_id)

    def handle_directive_color_auto_assign_requested(self, directive_id):
        """지시/협조사항 색상 태그 자동 부여."""
        from PyQt6.QtCore import QSettings

        selected = getattr(self, "selected_directive_ids", set())
        if (
            directive_id in selected
            and len(selected) > 1
            and not getattr(self, "selected_task_ids", set())
        ):
            self.auto_assign_color_tags_to_selection()
            return

        theme = QSettings("kimhyojin", "Dark Calendar").value("theme_color", "#4da6ff")
        auto_color = task_usecases.auto_assign_theme_color(theme)
        try:
            if task_usecases.update_directive_bg_color(db_directive, directive_id, auto_color):
                self.mark_panel_dirty(right=True)
                self.schedule_panel_refresh(right=True)
        except Exception:
            logger.exception(
                "Error auto-assigning directive color tag for directive_id=%s", directive_id
            )

    def handle_directive_color_clear_requested(self, directive_id):
        """지시/협조사항 색상 태그 제거."""
        try:
            if task_usecases.update_directive_bg_color(db_directive, directive_id, None):
                self.mark_panel_dirty(right=True)
                self.schedule_panel_refresh(right=True)
        except Exception:
            logger.exception("Error clearing directive color tag for directive_id=%s", directive_id)

    def handle_checklist_requested(self, task_id):
        """체크리스트 탭으로 수정 다이얼로그 열기."""
        self.open_modify_task_dialog(task_id, tab_index=2)

    def handle_alarm_clear_requested(self, task_id):
        """알람 제거."""
        if task_usecases.clear_task_alarm(db_task, task_id):
            QMessageBox.information(self, t("dialog.alarm.title"), t("dialog.alarm.removed"))
            self._refresh_all_panels()

    def _drop_read_only_tasks(self, task_ids):
        """Leave out tasks on read-only calendars; their remote copy would come back."""
        blocked = set(task_delete_usecases.read_only_task_ids(db_task, task_ids))
        if blocked and hasattr(self, "show_toast"):
            self.show_toast(
                t("dialog.task.calendar_read_only", "읽기 전용 캘린더"),
                t("gcal.errors.forbidden", "해당 캘린더에 대한 수정 권한이 없습니다."),
            )
        return [task_id for task_id in task_ids if task_id not in blocked]

    def handle_task_deleted(self, task_id):
        """Delete task(s), supporting multi-selection."""
        target_ids = task_usecases.resolve_delete_target_ids(self.selected_task_ids, task_id)

        count = len(target_ids)
        if count > 1:
            msg = t("dialog.common.delete_n_confirm", n=count)
        else:
            msg = t("dialog.common.delete_confirm")
        msg += "\n" + t("dialog.common.delete_sub_msg")

        reply = question_destructive(
            self,
            t("dialog.common.delete_title", "삭제 확인"),
            msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )

        if reply != QMessageBox.StandardButton.Yes:
            return
        target_ids = self._drop_read_only_tasks(target_ids)
        if not target_ids:
            return

        from calendar_app.shared.background_worker import DbTaskWorker

        def run_delete():
            from calendar_app.infrastructure.google_sync.helpers import (
                queue_task_delete_from_google,
            )

            return task_delete_usecases.delete_tasks_with_google_queue(
                db_task,
                target_ids,
                queue_delete_fn=lambda event_id, local_task_id, gcal_calendar_id: (
                    queue_task_delete_from_google(
                        self,
                        event_id,
                        local_task_id=local_task_id,
                        gcal_calendar_id=gcal_calendar_id,
                    )
                ),
            )

        def on_delete_finished(success, result):
            if success and result and result > 0:
                self.selected_task_ids.clear()
                self._update_selection_visuals()
                self._refresh_all_panels()
                self.wake_gcal_sync()
                self.show_toast(
                    t("dialog.common.delete_done"), t("dialog.common.delete_toast_n", n=result)
                )
            elif not success:
                logger.error("Task delete worker failed: %s", result)
                if hasattr(self, "show_toast"):
                    self.show_toast(
                        t("dialog.task.save_failed", "실패"),
                        t("dialog.common.delete_error", "삭제 중 오류가 발생했습니다."),
                    )

        worker = DbTaskWorker(run_delete)
        self._run_worker(worker, on_delete_finished)

    def delete_selected_directives(self):
        """선택된 지시/협조사항 삭제 (패널 우클릭 메뉴·위젯 항목 메뉴에서 호출).

        Del 키는 delete_selected_items가 처리하며 텍스트 입력 포커스도 그쪽에서 거른다.
        메뉴에서 고른 삭제는 검색창에 포커스가 남아 있어도 확인을 묻고 진행한다.
        """
        selected = getattr(self, "selected_directive_ids", set())
        if not selected:
            return

        ids = list(selected)
        count = len(ids)
        msg = (
            t("dialog.common.delete_n_confirm", n=count)
            if count > 1
            else t("dialog.common.delete_confirm")
        )

        reply = question_destructive(
            self,
            t("dialog.common.delete_title", "삭제 확인"),
            msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        deleted = db_directive.delete_directives(ids)
        if deleted:
            self.selected_directive_ids.clear()
            try:
                from calendar_app.presentation.panels.side_panel_renderer import (
                    _refresh_panel_selection_visuals,
                )

                _refresh_panel_selection_visuals(self)
            except Exception:
                logger.exception("지시사항 삭제 후 패널 선택 시각 갱신 실패")
            self.update_task_selection_status()
            # 지시·협조는 오른쪽 패널만 나열한다(좌측·중앙은 일정만 표시).
            self.schedule_panel_refresh(right=True)
            if hasattr(self, "show_toast"):
                toast_title = t("dialog.common.delete_done", "삭제 완료")
                toast_msg = t("dialog.common.delete_toast_n", "{n}개가 삭제되었습니다.").replace(
                    "{n}", str(deleted)
                )
                self.show_toast(toast_title, toast_msg)

    def _delete_selected_directives_without_prompt(self):
        selected = getattr(self, "selected_directive_ids", set())
        ids = [int(v) for v in selected]
        if not ids:
            return 0

        deleted = db_directive.delete_directives(ids)
        if deleted:
            self.selected_directive_ids.clear()
            try:
                from calendar_app.presentation.panels.side_panel_renderer import (
                    _refresh_panel_selection_visuals,
                )

                _refresh_panel_selection_visuals(self)
            except Exception:
                logger.exception("지시사항 일괄 삭제 후 패널 선택 시각 갱신 실패")
            self.update_task_selection_status()
        return int(deleted or 0)

    def delete_selected_items(self):
        if self._is_text_input_focused():
            return

        task_ids = [int(v) for v in getattr(self, "selected_task_ids", set())]
        directive_ids = [int(v) for v in getattr(self, "selected_directive_ids", set())]
        total_count = len(task_ids) + len(directive_ids)
        if total_count <= 0:
            return

        msg = (
            t("dialog.common.delete_n_confirm", n=total_count)
            if total_count > 1
            else t("dialog.common.delete_confirm")
        )
        msg += "\n" + t("dialog.common.delete_sub_msg")
        reply = question_destructive(
            self,
            t("dialog.common.delete_title", "삭제 확인"),
            msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        task_ids = self._drop_read_only_tasks(task_ids)

        deleted_directives = (
            self._delete_selected_directives_without_prompt() if directive_ids else 0
        )
        if not task_ids:
            self._refresh_all_panels()
            if deleted_directives > 0 and hasattr(self, "show_toast"):
                self.show_toast(
                    t("dialog.common.delete_done"),
                    t("dialog.common.delete_toast_n", n=deleted_directives),
                )
            return

        from calendar_app.shared.background_worker import DbTaskWorker

        def run_delete():
            from calendar_app.infrastructure.google_sync.helpers import (
                queue_task_delete_from_google,
            )

            return task_delete_usecases.delete_tasks_with_google_queue(
                db_task,
                task_ids,
                queue_delete_fn=lambda event_id, local_task_id, gcal_calendar_id: (
                    queue_task_delete_from_google(
                        self,
                        event_id,
                        local_task_id=local_task_id,
                        gcal_calendar_id=gcal_calendar_id,
                    )
                ),
            )

        def on_delete_finished(success, result):
            if success and result is not None:
                self.selected_task_ids.clear()
                self._update_selection_visuals()
                self._refresh_all_panels()
                self.wake_gcal_sync()
                deleted_total = int(result or 0) + deleted_directives
                if deleted_total > 0 and hasattr(self, "show_toast"):
                    self.show_toast(
                        t("dialog.common.delete_done"),
                        t("dialog.common.delete_toast_n", n=deleted_total),
                    )

        worker = DbTaskWorker(run_delete)
        self._run_worker(worker, on_delete_finished)

    def handle_task_resized(self, task_id, minutes):
        """일정 리사이즈 후 종료 시간을 갱신."""
        task = task_usecases.resize_task_and_get_sync_payload(db_task, task_id, minutes)
        if task:
            if hasattr(self, "wake_calendar_sync"):
                self.wake_calendar_sync()
            gcal_push_queue.enqueue(self, task, create_if_missing=True)
            self.selected_task_ids.clear()
            self._update_selection_visuals()
            self.schedule_panel_refresh(left=True, center=True)

    def delete_selected_tasks(self):
        if self._is_text_input_focused():
            return

        if self.selected_task_ids:
            self.handle_task_deleted(next(iter(self.selected_task_ids)))
            return

        clicked_date = getattr(self, "_last_clicked_date", None)
        if clicked_date:
            self.delete_all_tasks_on_date(clicked_date)

    def delete_all_tasks_on_date(self, target_date):
        """Delete all tasks on selected date."""
        date_str = (
            target_date.toString("yyyy-MM-dd")
            if hasattr(target_date, "toString")
            else str(target_date)
        )

        tasks = task_usecases.get_tasks_for_date(db_search, date_str)
        writable = self._drop_read_only_tasks([task.get("id") for task in tasks])
        if not writable:
            return

        count = len(writable)
        msg = (
            t(
                "dialog.common.delete_all_date_msg",
                "<b>{date}</b>의 일정 <b>{count}개</b>를 모두 삭제하시겠습니까?<br>관련된 체크리스트도 함께 삭제됩니다.",
            )
            .replace("{date}", date_str)
            .replace("{count}", str(count))
        )
        reply = question_destructive(
            self,
            t("dialog.common.delete_all_date_title", "날짜 일정 전체 삭제"),
            msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )

        if reply != QMessageBox.StandardButton.Yes:
            return

        from calendar_app.shared.background_worker import DbTaskWorker

        def run_delete():
            from calendar_app.infrastructure.google_sync.helpers import (
                queue_task_delete_from_google,
            )

            return task_delete_usecases.delete_tasks_on_date_with_google_queue(
                db_search,
                db_task,
                date_str,
                queue_delete_fn=lambda event_id, local_task_id, gcal_calendar_id: (
                    queue_task_delete_from_google(
                        self,
                        event_id,
                        local_task_id=local_task_id,
                        gcal_calendar_id=gcal_calendar_id,
                    )
                ),
            )

        def on_finished(success, result):
            if success and result and result > 0:
                self.selected_task_ids.clear()
                self._update_selection_visuals()
                self._refresh_all_panels()
                self.wake_gcal_sync()
                self.show_toast(
                    t("dialog.common.delete_done"), t("dialog.common.delete_toast_n", n=result)
                )

        worker = DbTaskWorker(run_delete)
        self._run_worker(worker, on_finished)

    def clear_task_selection(self):
        selected_directives = getattr(self, "selected_directive_ids", None)
        if not self.selected_task_ids and not selected_directives:
            return
        self.selected_task_ids.clear()
        if selected_directives is not None:
            selected_directives.clear()
        self._update_selection_visuals()

    def show_event_detail(self, task_id, task_name, deadline, priority, end_date):
        # 수정 다이얼로그로 대체됨(중복 팝업 방지)
        pass

    def handle_directive_status_changed(self, directive_id, new_status):
        """Change directive status."""
        try:
            if task_usecases.update_directive_status(db_directive, directive_id, new_status):
                self.schedule_panel_refresh(right=True)
                return True
        except Exception:
            logger.exception("Error updating directive status for directive_id=%s", directive_id)
        return False

    def handle_directive_priority_changed(self, directive_id, priority):
        """Change directive priority."""
        try:
            if task_usecases.update_directive_priority(db_directive, directive_id, priority):
                self.schedule_panel_refresh(right=True)
        except Exception:
            logger.exception("Error updating directive priority for directive_id=%s", directive_id)

    def toggle_checklist_item(self, link_id):
        if task_usecases.toggle_checklist_item(db_checklist, db_task, link_id):
            self._refresh_all_panels()

    def reset_checklist_items(self, task_id):
        if db_checklist.reset_checklist_items(task_id):
            self._refresh_all_panels()

    def toggle_routine_step(self, step_id):
        self.toggle_checklist_item(step_id)

    def copy_subscription_to_local(self, task_row):
        """구독 일정을 로컬 일정으로 복사: 정보를 미리 채운 등록 다이얼로그를 팝업하여 사용자가 확인하도록 함."""
        if not task_row:
            return

        from PyQt6.QtCore import QDate, QDateTime, QTime

        # Parse start/end datetime
        start_raw = str(task_row.get("_start_raw") or task_row.get("deadline") or "").strip()
        is_all_day = bool(task_row.get("all_day", False))
        # Subscription providers represent all-day ``end`` as an exclusive
        # boundary.  The month renderer normalizes it to the inclusive
        # ``end_date`` displayed to the user, so copying must use that value.
        if is_all_day:
            end_raw = str(task_row.get("end_date") or task_row.get("_end_raw") or "").strip()
        else:
            end_raw = str(task_row.get("_end_raw") or task_row.get("end_date") or "").strip()

        start_d = QDate.currentDate()
        start_t = QTime(9, 0)
        end_d = None
        end_t = None

        if start_raw:
            # Try full datetime first
            dt = QDateTime.fromString(start_raw[:19].replace("T", " "), "yyyy-MM-dd HH:mm:ss")
            if not dt.isValid():
                dt = QDateTime.fromString(start_raw[:16].replace("T", " "), "yyyy-MM-dd HH:mm")

            if dt.isValid():
                start_d = dt.date()
                start_t = dt.time()
            else:
                d = QDate.fromString(start_raw[:10], "yyyy-MM-dd")
                if d.isValid():
                    start_d = d

        if end_raw:
            dt = QDateTime.fromString(end_raw[:19].replace("T", " "), "yyyy-MM-dd HH:mm:ss")
            if not dt.isValid():
                dt = QDateTime.fromString(end_raw[:16].replace("T", " "), "yyyy-MM-dd HH:mm")

            if dt.isValid():
                end_d = dt.date()
                end_t = dt.time()
            else:
                d = QDate.fromString(end_raw[:10], "yyyy-MM-dd")
                if d.isValid():
                    end_d = d

        prefill = {
            "name": task_row.get("name") or "",
            "memo": task_row.get("description") or "",
            "location": task_row.get("location") or "",
            "bg_color": task_row.get("bg_color"),
            "all_day": is_all_day,
        }
        # open_task_dialog를 통해 다이얼로그 팝업 (사용자가 최종 '등록' 클릭 시 저장됨)
        # 이 방식이 사용자에게 명확한 '진입점(버튼)'과 '종료점(등록 완료)'을 제공함.
        if hasattr(self, "open_task_dialog"):
            self.open_task_dialog(
                initial_date=start_d,
                initial_time=start_t,
                end_date=end_d,
                end_time=end_t,
                prefill_dict=prefill,
            )
