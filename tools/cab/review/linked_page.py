import hashlib
import json
import os
from functools import partial
from pathlib import Path

from PySide6.QtCore import QSettings, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QImage, QImageReader
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QTabBar,
    QVBoxLayout,
    QWidget,
)

from .canvas import ImageCanvas, PredictionCanvas, bind_shortcut
from .data import CATEGORIES, MANUAL_CONFIRMATION_CATEGORY, UNCERTAIN_CATEGORY
from .linked_data import REVIEW_FOLDERS, DetectionSplit, review_data
from .review_navigation import ImageProgress, machine_for, pending_image


class ExposureReference(QStackedWidget):
    def __init__(self):
        super().__init__()
        self.canvas = ImageCanvas()
        self.message = QLabel()
        self.message.setWordWrap(True)
        self.message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.addWidget(self.canvas)
        self.addWidget(self.message)
        self.loaded_path = None

    def show_image(self, path, missing_message):
        if path is not None and path == self.loaded_path:
            return
        self.loaded_path = None
        if path is not None and path.is_file():
            image = QImageReader(str(path), path.suffix[1:].encode("ascii")).read()
            if not image.isNull():
                self.setCurrentWidget(self.canvas)
                self.canvas.set_image(image, image.size().toTuple())
                self.loaded_path = path
                return
        self.canvas.clear_image()
        self.message.setText(missing_message)
        self.setCurrentWidget(self.message)


class LinkedPage(QWidget):
    image_changed = Signal()

    def __init__(self, notify, *, settings=None):
        super().__init__()
        self.notify = notify
        self.store = None
        self.selected = None
        self.history = []
        self.image = QImage()
        self.settings = settings if settings is not None else QSettings("ChangRui", "CabToolboxReview")
        self.session_key = None
        self.seen = {}
        self.scope_ids = []
        self.split_sizes = {}
        self.exposure_root = None
        self.exposure_sources = {}
        self.full_frames = {}
        self.frame_buttons = {}
        layout = QVBoxLayout(self)
        panes = QSplitter(Qt.Orientation.Horizontal)
        layout.addWidget(panes, 1)
        sidebar = QWidget()
        workspace = QWidget()
        workspace_layout = QVBoxLayout(workspace)
        workspace_layout.setContentsMargins(0, 0, 0, 0)
        rows = QSplitter(Qt.Orientation.Vertical)
        panes.addWidget(sidebar)
        panes.addWidget(workspace)
        workspace_layout.addWidget(rows, 1)
        panes.setChildrenCollapsible(False)
        panes.setStretchFactor(1, 1)
        panes.setSizes([215, 1070])
        reference_row, working_row = QSplitter(), QSplitter()
        rows.addWidget(reference_row)
        rows.addWidget(working_row)
        rows.setChildrenCollapsible(False)
        self.low_context, self.low_near = ExposureReference(), ExposureReference()
        for title, reference in (
            ("普通曝光 · 报警点定位（参考）", self.low_context),
            ("普通曝光 · 报警点近景（参考）", self.low_near),
        ):
            panel = QWidget()
            column = QVBoxLayout(panel)
            column.setContentsMargins(4, 0, 4, 0)
            column.addWidget(QLabel(title))
            column.addWidget(reference, 1)
            reference_row.addWidget(panel)
        left, right = QWidget(), QWidget()
        working_row.addWidget(left)
        working_row.addWidget(right)
        for row in (reference_row, working_row):
            row.setChildrenCollapsible(False)
            row.setSizes([625, 445])
        reference_row.splitterMoved.connect(lambda pos, index: working_row.setSizes(reference_row.sizes()))
        working_row.splitterMoved.connect(lambda pos, index: reference_row.setSizes(working_row.sizes()))
        navigation = QVBoxLayout(sidebar)
        navigation.setContentsMargins(0, 0, 0, 0)
        self.splits = QComboBox()
        self.splits.setAccessibleName("数据划分")
        self.machine = QComboBox()
        self.machine.addItems(["全部机器", "T1", "T2"])
        self.machine.setAccessibleName("机器筛选")
        filters = QHBoxLayout()
        filters.addWidget(self.splits, 1)
        filters.addWidget(self.machine, 1)
        navigation.addLayout(filters)
        category_row = QHBoxLayout()
        category_row.addWidget(QLabel("当前分类"))
        self.category_filter = QComboBox()
        self.category_filter.setAccessibleName("按当前分类筛选图片")
        self.category_filter.addItem("全部类别")
        self.category_filter.addItems(
            [*CATEGORIES, UNCERTAIN_CATEGORY, MANUAL_CONFIRMATION_CATEGORY, "待分类"]
        )
        category_row.addWidget(self.category_filter, 1)
        navigation.addLayout(category_row)
        self.pending_only = QCheckBox("仅显示待复核")
        navigation.addWidget(self.pending_only)
        self.seen_tabs = QTabBar()
        self.seen_tabs.setObjectName("reviewStatusTabs")
        self.seen_tabs.setStyleSheet("QTabBar#reviewStatusTabs::tab { min-width: 0px; padding: 6px 3px; }")
        self.seen_tabs.setUsesScrollButtons(False)
        self.seen_tabs.setElideMode(Qt.TextElideMode.ElideNone)
        self.seen_tabs.addTab("未看过 (0)")
        self.seen_tabs.addTab("已看过 (0)")
        navigation.addWidget(self.seen_tabs)
        self.files = QListWidget()
        self.files.setAccessibleName("复核图片列表")
        self.files.setUniformItemSizes(True)
        navigation.addWidget(self.files, 1)
        self.mark_unseen = QPushButton("标回未看过")
        self.mark_unseen.setEnabled(False)
        navigation.addWidget(self.mark_unseen)
        nav = QHBoxLayout()
        for label, key, delta in [("上一张", "A", -1), ("下一张", "D", 1)]:
            button = QPushButton(label)
            button.setToolTip(key)
            button.clicked.connect(partial(self.step, delta))
            bind_shortcut(self, [key], partial(self.step, delta))
            nav.addWidget(button)
        navigation.addLayout(nav)
        self.counts = QLabel()
        self.counts.setWordWrap(True)
        self.counts.setStyleSheet("color: #f1f5fb; background: #29384a; padding: 6px 10px; font-size: 15px;")
        layout.insertWidget(0, self.counts)
        detection, classification = QVBoxLayout(left), QVBoxLayout(right)
        for column in (detection, classification):
            column.setContentsMargins(4, 0, 4, 0)
        toolbar = QHBoxLayout()
        self.box_counts = QLabel("检测框 0 · 参考框 0")
        self.box_counts.setWordWrap(True)
        toolbar.addWidget(self.box_counts, 1)
        self.draw = QPushButton("R  画 NG 框")
        self.draw.setCheckable(True)
        toolbar.addWidget(self.draw)
        fit = QPushButton("适应窗口")
        fit.setToolTip("Home")
        toolbar.addWidget(fit)
        self.delete = QPushButton("仅移除检测框")
        self.delete.setToolTip("Delete · 移除或恢复左侧框，局部图仍可分类")
        toolbar.addWidget(self.delete)
        self.model_entry = QPushButton("模型对照")
        self.model_entry.setCheckable(True)
        self.model_entry.setVisible(Path(os.environ.get("CAB_WORKBENCH_WORKER", "")).is_file())
        self.model_entry.setToolTip("选择本机模型，对当前切片运行检测和分类")
        toolbar.addWidget(self.model_entry)
        detection.addLayout(toolbar)
        self.model_panel = None
        self.model_entry.toggled.connect(partial(self.toggle_model_panel, detection))
        self.canvas = PredictionCanvas()
        detection.addWidget(self.canvas, 1)
        image_actions = QHBoxLayout()
        tip = QLabel("拖动画框 · 选中后可移动或拖动四角 · 滚轮缩放")
        tip.setWordWrap(True)
        image_actions.addWidget(tip, 1)
        for exposure, title in (("low", "普通曝光整图"), ("high", "高曝光整图")):
            button = QPushButton(title)
            button.hide()
            button.clicked.connect(partial(self.open_full_frame, exposure))
            self.frame_buttons[exposure] = button
            image_actions.addWidget(button)
        self.exclude_image = QPushButton("仅排除整图检测")
        self.exclude_image.setToolTip("整张图及其所有框退出检测训练，右侧局部图仍可分类")
        self.exclude_image.clicked.connect(self.toggle_image_exclusion)
        image_actions.addWidget(self.exclude_image)
        detection.addLayout(image_actions)
        labels = QHBoxLayout()
        labels.setSpacing(8)
        self.original_alarm = QLabel("—")
        self.current_category = QLabel("—")
        for title, label, name, background, border, foreground, font_size in (
            ("原报警", self.original_alarm, "originalAlarm", "#283343", "#42536a", "#f2f5f9", 20),
            ("当前分类", self.current_category, "currentCategory", "#183c36", "#397766", "#d2faec", 22),
        ):
            card = QFrame()
            card.setObjectName(name)
            card.setStyleSheet(
                f"QFrame#{name} {{ background: {background}; border: 1px solid {border}; border-radius: 8px; }}"
            )
            content = QVBoxLayout(card)
            content.setContentsMargins(12, 8, 12, 8)
            content.setSpacing(3)
            caption = QLabel(title)
            caption.setStyleSheet("color: #c2cfdb; font-size: 13px;")
            label.setAccessibleName(title)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            label.setStyleSheet(f"color: {foreground}; font-size: {font_size}px; font-weight: 700;")
            content.addWidget(caption)
            content.addWidget(label)
            labels.addWidget(card, 1)
        self.targets = QComboBox()
        self.targets.setAccessibleName("选择要复判的框")
        target_bar = QHBoxLayout()
        target_bar.addWidget(QLabel("高曝光 · 当前框"))
        target_bar.addWidget(self.targets, 1)
        classification.addLayout(target_bar)
        self.crop = ImageCanvas()
        classification.addWidget(self.crop, 1)
        self.exclude_crop = QPushButton("仅排除当前分类样本")
        self.exclude_crop.setToolTip("此局部图退出分类训练，检测框继续保留，可恢复")
        self.exclude_crop.clicked.connect(self.toggle_crop_exclusion)
        classification.addWidget(self.exclude_crop)
        buttons = QGridLayout()
        self.categories = {}
        for index, (label, key, category) in enumerate(
            [(f"{i:02d}", str(i) if i < 10 else "I", name) for i, name in enumerate(CATEGORIES)]
            + [("", "X", UNCERTAIN_CATEGORY), ("", "Z", MANUAL_CONFIRMATION_CATEGORY)]
        ):
            button = QPushButton(f"{label or key}  {category}")
            keys = [key, "F"] if category == "误报" else [key]
            button.setToolTip(" / ".join(keys))
            button.setCheckable(True)
            button.setStyleSheet(
                "QPushButton {font-size: 14px; min-height: 22px;} "
                "QPushButton:checked {background: #166b57; border-color: #69d3b4;}"
            )
            button.clicked.connect(partial(self.classify, category))
            self.categories[category] = button
            buttons.addWidget(button, index // 5, index % 5)
            bind_shortcut(self, keys, partial(self.classify, category, advance=True))
        review_actions = QHBoxLayout()
        self.confirm_button = QPushButton("Enter  确认并前进")
        self.confirm_button.setProperty("primary", True)
        self.confirm_button.clicked.connect(self.confirm)
        review_actions.addWidget(self.confirm_button)
        undo = QPushButton("Ctrl+Z  撤销改判")
        undo.clicked.connect(self.undo)
        review_actions.addWidget(undo)
        decisions = QVBoxLayout()
        decisions.addLayout(labels)
        decisions.addLayout(review_actions)
        footer = QHBoxLayout()
        footer.addLayout(decisions, 2)
        footer.addLayout(buttons, 3)
        workspace_layout.addLayout(footer)
        rows.setSizes([235, 345])
        self.splits.currentIndexChanged.connect(self.change_split)
        self.machine.currentIndexChanged.connect(self.filter_changed)
        self.category_filter.currentIndexChanged.connect(self.filter_changed)
        self.pending_only.toggled.connect(self.filter_changed)
        self.seen_tabs.currentChanged.connect(self.filter_changed)
        self.files.currentRowChanged.connect(self.show_image)
        self.mark_unseen.clicked.connect(self.reset_seen)
        self.targets.currentIndexChanged.connect(lambda: self.select_box(self.targets.currentData()))
        self.canvas.box_selected.connect(self.select_box)
        self.draw.toggled.connect(self.canvas.set_draw_mode)
        fit.clicked.connect(self.canvas.fit_image)
        self.canvas.box_created.connect(lambda rect: self.save(rect=rect))
        self.canvas.box_edited.connect(lambda key, rect: self.save(key, rect=rect))
        self.delete.clicked.connect(self.delete_selected)
        bind_shortcut(self, ["R"], self.draw.click)
        bind_shortcut(self, ["Esc"], self.cancel_drawing)
        bind_shortcut(self, ["Home"], self.canvas.fit_image)
        bind_shortcut(self, ["Delete"], self.delete_selected)
        bind_shortcut(self, ["Return", "Enter"], self.confirm)
        bind_shortcut(self, ["Ctrl+R"], self.refresh_current)
        bind_shortcut(self, ["Ctrl+Z"], self.undo)

    def open(self, paths, first):
        self.history.clear()
        root = first.path.parent
        if root.name in REVIEW_FOLDERS:
            root = root.parent
        self.exposure_root = root / "普通曝光"
        self.frame_root = root / "现场整图"
        try:
            frames = json.loads((self.frame_root / "整图索引.json").read_bytes())
        except (OSError, ValueError):
            frames = {}
        self.full_frames = frames if isinstance(frames, dict) else {}
        for button in self.frame_buttons.values():
            button.setVisible(bool(self.full_frames))
        try:
            self.exposure_sources = json.loads((self.exposure_root / "原框对应.json").read_bytes())
        except (OSError, ValueError):
            self.exposure_sources = {}
        if not isinstance(self.exposure_sources, dict):
            self.exposure_sources = {}
        package = hashlib.sha256(str(root.resolve()).casefold().encode()).hexdigest()
        self.session_key = f"linked/{package}/position"
        try:
            position = json.loads(self.settings.value(self.session_key, "{}"))
        except (TypeError, ValueError):
            position = {}
        if not isinstance(position, dict):
            position = {}
        self.split_sizes = {}
        with QSignalBlocker(self.splits):
            self.splits.clear()
            for path in paths:
                self.splits.addItem(path.parent.name, path)
                try:
                    images = first.images if path == first.path else review_data(path.read_bytes())["images"]
                    self.split_sizes[path] = len(images)
                except (OSError, ValueError, TypeError, KeyError):
                    self.split_sizes[path] = None
            self.splits.setCurrentIndex(max(0, self.splits.findText(position.get("split", ""))))
        with QSignalBlocker(self.machine), QSignalBlocker(self.pending_only), QSignalBlocker(self.seen_tabs):
            self.machine.setCurrentIndex(max(0, self.machine.findText(position.get("machine", ""))))
            self.pending_only.setChecked(position.get("pending", False) is True)
            self.seen_tabs.setCurrentIndex(int(position.get("seen", False) is True))
        with QSignalBlocker(self.category_filter):
            self.category_filter.setCurrentIndex(
                max(0, self.category_filter.findText(position.get("category", "")))
            )
        same_split = self.splits.currentText() == position.get("split")
        image_id = position.get("image") if same_split else None
        selected = position.get("box") if same_split else None
        if self.splits.currentData() == first.path:
            self.load_split(first, image_id, selected)
        else:
            self.change_split(image_id=image_id, selected=selected)
        self.canvas.setFocus()

    @property
    def image_id(self):
        item = self.files.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    @property
    def current_image_path(self):
        if self.image.isNull() or self.image_id is None:
            return None
        return self.store.path.parent / self.store.images[self.image_id]["file_name"]

    def remember_position(self):
        if self.store and self.session_key:
            position = dict(
                split=self.splits.currentText(),
                machine=self.machine.currentText(),
                category=self.category_filter.currentText(),
                pending=self.pending_only.isChecked(),
                seen=self.seen_tabs.currentIndex() == 1,
                image=self.image_id,
                box=self.selected,
            )
            self.settings.setValue(self.session_key, json.dumps(position))
            self.settings.sync()

    def change_split(self, *_args, image_id=None, selected=None):
        try:
            self.load_split(DetectionSplit(self.splits.currentData()), image_id, selected)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.load_split(None)
            self.notify(f"标注读取失败 · {exc}")

    def load_split(self, store, image_id=None, selected=None, *, reveal=False):
        self.store = store
        self.seen = {}
        if store:
            self.split_sizes[store.path] = len(store.images)
            self.progress = ImageProgress(store.path)
            try:
                self.seen = self.progress.read()
            except (OSError, ValueError) as exc:
                self.notify(f"复核进度读取失败 · {exc}")
            if reveal and image_id in store.images:
                if self.category_filter.currentIndex() and not self.matches_category(
                    store.boxes.get(selected, {})
                ):
                    with QSignalBlocker(self.category_filter):
                        self.category_filter.setCurrentIndex(0)
                with (
                    QSignalBlocker(self.machine),
                    QSignalBlocker(self.pending_only),
                    QSignalBlocker(self.seen_tabs),
                ):
                    if (
                        self.machine.currentIndex()
                        and machine_for(store.images[image_id]) != self.machine.currentText()
                    ):
                        self.machine.setCurrentIndex(0)
                    if not pending_image(store.by_image[image_id]):
                        self.pending_only.setChecked(False)
                    self.seen_tabs.setCurrentIndex(int(self.is_seen(image_id)))
        self.fill_files(image_id)
        if selected and self.targets.findData(selected) >= 0 and self.matches_category(store.boxes[selected]):
            self.select_box(selected)

    def is_seen(self, image_id):
        return self.seen.get(str(image_id)) == self.store.images[image_id]["file_name"]

    def filter_changed(self):
        self.fill_files(self.image_id)

    def matches_category(self, box):
        return (
            self.category_filter.currentIndex() == 0
            or (box.get("defect_type") or "待分类") == self.category_filter.currentText()
        )

    def matching_target(self, start=1):
        for index in range(start, self.targets.count()):
            key = self.targets.itemData(index)
            if self.matches_category(self.store.boxes[key]):
                return key
        return None

    def fill_files(self, image_id=None, *, reload_image=True):
        previous_id = self.image_id
        machine = self.machine.currentText() if self.machine.currentIndex() > 0 else None
        images = self.store.images if self.store else {}
        machine_ids = [key for key, image in images.items() if not machine or machine_for(image) == machine]
        if self.category_filter.currentIndex():
            machine_ids = [
                key for key in machine_ids if any(self.matches_category(b) for b in self.store.by_image[key])
            ]
        pending = {key for key in machine_ids if pending_image(self.store.by_image[key])}
        self.scope_ids = (
            [key for key in machine_ids if key in pending] if self.pending_only.isChecked() else machine_ids
        )
        self.pending_count = len(pending)
        seen_count = sum(self.is_seen(key) for key in self.scope_ids)
        self.seen_tabs.setTabText(0, f"未看过 ({len(self.scope_ids) - seen_count})")
        self.seen_tabs.setTabText(1, f"已看过 ({seen_count})")
        seen_tab = self.seen_tabs.currentIndex() == 1
        row = 0 if reload_image else max(0, self.files.currentRow())
        with QSignalBlocker(self.files):
            self.files.clear()
            for ordinal, key in enumerate(self.scope_ids, 1):
                if self.is_seen(key) != seen_tab:
                    continue
                name = self.store.images[key]["file_name"]
                label = f"{ordinal}   {name}"
                if images[key].get("detection_excluded"):
                    label += " · 已排除检测"
                item = QListWidgetItem(f"{label} · 待复核" if key in pending else label)
                item.setData(Qt.ItemDataRole.UserRole, key)
                item.setToolTip(item.text())
                if key == image_id:
                    row = self.files.count()
                self.files.addItem(item)
            self.files.setCurrentRow(min(row, self.files.count() - 1))
        if reload_image or self.image_id != previous_id:
            self.show_image()
        else:
            self.update_counts()
            self.remember_position()

    def update_counts(self):
        total = sum(self.split_sizes.values()) if None not in self.split_sizes.values() else "未知"
        ordinal = self.scope_ids.index(self.image_id) + 1 if self.image_id is not None else "—"
        self.counts.setText(
            f"数据包共 {total} 张    {self.splits.currentText()} · {self.machine.currentText()} · {self.category_filter.currentText()}"
            f"    当前第 {ordinal} / {len(self.scope_ids)} 张    {self.seen_tabs.tabText(0)}"
            f"    {self.seen_tabs.tabText(1)}    待复核 {self.pending_count} 张"
        )
        self.mark_unseen.setEnabled(self.image_id is not None and self.is_seen(self.image_id))

    def set_seen(self, seen):
        try:
            self.seen = self.progress.update(self.store.images[self.image_id], seen)
        except (OSError, ValueError) as exc:
            self.notify(f"复核进度保存失败 · {exc}")
            return False
        return True

    def reset_seen(self):
        if self.image_id is not None and self.set_seen(False):
            self.fill_files()
            self.notify("已标回未看过")

    def step(self, delta):
        current = self.image_id
        if current is None:
            return
        index = self.scope_ids.index(current)
        if delta < 0:
            candidates = reversed(self.scope_ids[:index])
        else:
            if not self.image.isNull() and not self.set_seen(True):
                return
            after = self.scope_ids[index + 1 :]
            if self.seen_tabs.currentIndex() == 0:
                candidates = (key for key in after + self.scope_ids[:index] if not self.is_seen(key))
            else:
                candidates = sorted(after, key=lambda key: not self.is_seen(key))
        target = next(
            (
                key
                for key in candidates
                if (self.store.path.parent / self.store.images[key]["file_name"]).is_file()
            ),
            None,
        )
        if target is not None:
            with QSignalBlocker(self.seen_tabs):
                self.seen_tabs.setCurrentIndex(int(self.is_seen(target)))
        elif delta < 0:
            return
        self.fill_files(target if target is not None else current, reload_image=False)
        if delta > 0 and self.seen_tabs.currentIndex() == 0 and self.files.count() == 0:
            self.notify("当前筛选范围已全部看过")

    def toggle_model_panel(self, layout, visible):
        if self.model_panel is None:
            from .model_compare import ModelComparePanel

            self.model_panel = ModelComparePanel(self)
            layout.insertWidget(1, self.model_panel)
            self.model_panel.predictions_changed.connect(self.canvas.set_predictions)
            self.canvas.prediction_selected.connect(self.model_panel.select_prediction)
            self.image_changed.connect(self.update_model_image)
            self.model_panel.set_image(self.current_image_path)
        if not visible:
            self.model_panel.show_boxes.setChecked(False)
            self.canvas.set_predictions([])
        self.model_panel.setVisible(visible)

    def update_model_image(self):
        panel = self.model_panel
        panel.set_image(self.current_image_path)
        if self.model_entry.isChecked() and panel.show_boxes.isChecked():
            self.canvas.set_predictions(panel.results)

    def cancel_drawing(self):
        self.draw.setChecked(False)
        self.canvas.cancel()

    def refresh_current(self):
        if self.store is None:
            return
        image_id, selected = self.image_id, self.selected
        try:
            store = DetectionSplit(self.store.path)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.notify(f"刷新失败 · {exc}")
            return
        self.load_split(store, image_id, selected)

    def full_frame_path(self, exposure):
        if not self.store or self.image_id is None:
            return None
        group = self.store.images.get(self.image_id, {}).get("source_group")
        record = self.full_frames.get(group)
        name = record.get(exposure) if isinstance(record, dict) else None
        if not isinstance(name, str) or Path(name).name != name or ":" in name:
            return None
        if Path(name).suffix.lower() not in (".png", ".bmp", ".jpg", ".jpeg", ".tif", ".tiff"):
            return None
        path = self.frame_root / ("普通曝光" if exposure == "low" else "高曝光") / name
        return path if path.is_file() else None

    def open_full_frame(self, exposure):
        path = self.full_frame_path(exposure)
        if path:
            from tools.changrui.widget import ChangRuiViewerWidget

            if not hasattr(self, "viewer"):
                self.viewer = ChangRuiViewerWidget()
            self.viewer.load_image(path)
            self.viewer.showNormal()
            self.viewer.raise_()
        else:
            self.notify("无法打开这条检测记录的现场整图")

    def show_image(self):
        self.draw.setChecked(False)
        self.canvas.clear_image()
        self.image = QImage()
        image_id = self.image_id
        if self.store and image_id is not None:
            info = self.store.images[image_id]
            path = self.store.path.parent / info["file_name"]
            image = QImageReader(str(path)).read() if path.is_file() else QImage()
            if image.size().toTuple() == (info["width"], info["height"]) and not image.isNull():
                self.image = image
                self.canvas.set_image(image, (image.width(), image.height()))
            else:
                self.notify(f"无法打开图片或尺寸与标注不符 · {path.name}")
        for exposure, button in self.frame_buttons.items():
            path = self.full_frame_path(exposure)
            button.setEnabled(path is not None)
            button.setToolTip(str(path) if path else "数据包中缺少这条记录的对应曝光整图")
        self.render_boxes()
        self.update_counts()
        self.image_changed.emit()

    def render_boxes(self, selected=None):
        self.canvas.cancel()
        boxes = [] if self.image.isNull() else self.store.by_image[self.image_id]
        shapes = []
        self.targets.blockSignals(True)
        self.targets.clear()
        self.targets.addItem("请选择或新画一个框", None)
        image_excluded = self.store and self.store.images.get(self.image_id, {}).get("detection_excluded")
        ordered = sorted(boxes, key=lambda entry: (bool(entry.get("detection_excluded")), entry["id"]))
        for index, box in enumerate(ordered, 1):
            x, y, w, h = box["bbox"]
            key = str(box["id"])
            label = box.get("defect_type") or "待分类"
            if not image_excluded and not box.get("detection_excluded"):
                reference = key in self.store.classification_reference_ids
                role = "分类参考" if reference else "检测 NG"
                shapes.append(
                    {
                        "id": key,
                        "rect": [x, y, x + w, y + h],
                        "category": f"{role} · {label}",
                        "reference_only": reference,
                    }
                )
            suffix = " · 已排除分类" if box.get("classification_excluded") else ""
            if box.get("detection_excluded"):
                suffix += " · 已移除检测框"
            self.targets.addItem(f"{index} · {label}{suffix}", key)
        self.targets.blockSignals(False)
        references = sum(shape["reference_only"] for shape in shapes)
        self.box_counts.setText(f"检测框 {len(shapes) - references} · 参考框 {references}")
        self.canvas.set_boxes(shapes)
        self.select_box(
            selected if selected and self.targets.findData(selected) >= 0 else self.matching_target()
        )

    def select_box(self, key):
        self.selected = key if key and self.targets.findData(key) >= 0 else None
        self.canvas.select_box(self.selected)
        self.targets.blockSignals(True)
        self.targets.setCurrentIndex(max(0, self.targets.findData(self.selected)))
        self.targets.blockSignals(False)
        box = self.store.boxes[self.selected] if self.selected else None
        reported = (self.store.original_alarm_for(box) or "无记录") if box else "—"
        current = (box.get("defect_type") or "待分类") if box else "—"
        self.original_alarm.setText(reported)
        self.current_category.setText(current)
        self.show_exposure(box)
        has_image = self.store is not None and self.image_id in self.store.images
        image_excluded = has_image and self.store.images[self.image_id].get("detection_excluded")
        crop_excluded = box and box.get("classification_excluded")
        self.exclude_image.setEnabled(has_image)
        self.exclude_image.setText("恢复整图检测" if image_excluded else "仅排除整图检测")
        self.exclude_crop.setEnabled(bool(box))
        self.exclude_crop.setText("恢复当前分类样本" if crop_excluded else "仅排除当前分类样本")
        self.draw.setEnabled(not self.image.isNull() and not image_excluded)
        self.canvas.interactive = self.draw.isEnabled()
        self.delete.setEnabled(bool(box) and not image_excluded)
        self.delete.setText("恢复检测框" if box and box.get("detection_excluded") else "仅移除检测框")
        self.confirm_button.setEnabled(not self.image.isNull())
        for name, button in self.categories.items():
            button.setEnabled(bool(box) and not crop_excluded)
            button.setChecked(bool(box and box.get("defect_type") == name))
        self.remember_position()

    def show_exposure(self, box):
        sample = None
        message = "请选择一个框"
        if box:
            x, y, w, h = box["bbox"]
            image = self.image.copy(int(x), int(y), max(1, int(x + w) - int(x)), max(1, int(y + h) - int(y)))
            self.crop.set_image(image, image.size().toTuple())
            samples = box.get("source_samples")
            if not samples:
                name = self.store.images[box["image_id"]]["file_name"]
                by_box = self.exposure_sources.get(name)
                samples = by_box.get(self.selected) if isinstance(by_box, dict) else None
            message = "此框没有唯一对应的普通曝光样本"
            if isinstance(samples, list) and len(samples) == 1:
                key = samples[0]
                if isinstance(key, str) and key and Path(key).name == key and ":" not in key:
                    sample = key
        else:
            self.crop.clear_image()
        for reference, folder, extension in (
            (self.low_context, "定位", ".jpg"),
            (self.low_near, "近景", ".png"),
        ):
            path = (
                self.exposure_root / folder / (sample + extension) if sample and self.exposure_root else None
            )
            reference.show_image(path, f"普通曝光{folder}图缺失或无法读取" if path else message)

    def classify(self, category, *, advance=False):
        if not self.selected:
            self.notify("请先选择或新画一个 NG 框")
            return
        if not self.categories[category].isEnabled():
            return
        key = self.selected
        following = self.matching_target(self.targets.currentIndex() + 1)
        previous = self.store.boxes[key]
        image_id = self.image_id
        if not self.save(key, category=category, update_queue=False):
            return
        current = self.store.boxes[key]
        if current != previous:
            self.history.append((self.store.path, image_id, previous, current))
        if advance:
            if following is not None:
                self.select_box(following)
                # Let the operator finish the remaining boxes when this edit resolves
                # the last pending box in a pending-only queue.
                if not self.pending_only.isChecked() or pending_image(self.store.by_image[image_id]):
                    self.fill_files(image_id, reload_image=False)
            else:
                self.step(1)
        else:
            self.fill_files(image_id, reload_image=False)
            if self.image_id == image_id and not self.matches_category(current):
                self.select_box(self.matching_target())

    def confirm(self):
        if self.selected:
            if self.store.boxes[self.selected].get("classification_excluded"):
                following = self.matching_target(self.targets.currentIndex() + 1)
                if following is None:
                    self.step(1)
                else:
                    self.select_box(following)
                return
            category = self.store.boxes[self.selected].get("defect_type")
            if category in self.categories:
                self.classify(category, advance=True)
            else:
                self.notify("请先给选中的 NG 框归类")
        elif not self.image.isNull() and not self.canvas.box_items:
            self.step(1)
        else:
            self.notify("请先选择要确认的框")

    def undo(self):
        if not self.history:
            self.notify("没有可撤销的改判")
            return
        path, image_id, before, after = self.history[-1]
        try:
            store = DetectionSplit(path)
            selected = store.restore_classification(image_id, before, after)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.notify(f"撤销失败 · {exc}")
            return
        self.history.pop()
        self.splits.blockSignals(True)
        self.splits.setCurrentIndex(self.splits.findData(path))
        self.splits.blockSignals(False)
        self.load_split(store, image_id, selected, reveal=True)
        self.notify("已撤销上一次改判")

    def toggle_image_exclusion(self):
        image_id = self.image_id
        excluded = not self.store.images[image_id].get("detection_excluded")
        try:
            self.store.set_image_excluded(image_id, excluded)
        except (ValueError, OSError, KeyError) as exc:
            self.refresh_current()
            self.notify(f"保存失败 · {exc}")
            return
        self.draw.setChecked(False)
        self.render_boxes(self.selected)
        self.fill_files(image_id, reload_image=False)
        self.notify("整图已退出检测训练，右侧局部图仍可分类" if excluded else "已恢复整图检测")

    def toggle_crop_exclusion(self):
        excluded = not self.store.boxes[self.selected].get("classification_excluded")
        if self.save(self.selected, excluded=excluded):
            self.notify("当前局部图已退出分类训练" if excluded else "已恢复当前分类样本")

    def delete_selected(self):
        if self.delete.isEnabled() and self.selected:
            excluded = not self.store.boxes[self.selected].get("detection_excluded")
            if self.save(self.selected, detection_excluded=excluded):
                self.notify("已移除检测框，右侧局部图仍可分类" if excluded else "已恢复检测框")

    def save(self, key=None, *, update_queue=True, **changes):
        if self.image.isNull():
            return False
        try:
            selected = self.store.save_box(self.image_id, key, **changes)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            self.render_boxes(key)
            self.notify(f"保存失败 · {exc}")
            return False
        self.draw.setChecked(False)
        self.render_boxes(selected)
        if update_queue:
            self.fill_files(self.image_id, reload_image=False)
        self.notify(
            "已保存 · " + (changes.get("category") or ("已删除选中框" if changes.get("remove") else "NG 框"))
        )
        return True
