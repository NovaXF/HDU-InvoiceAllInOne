"""Finance workbench using the application's shared QSS and theme tokens."""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from PySide6.QtCore import QDate, QPoint, QRect, QSize, Qt, QThread, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDateEdit, QDialog, QDialogButtonBox,
    QFileDialog, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QInputDialog,
    QLabel, QLineEdit, QListView, QMenu, QMessageBox, QPushButton, QSizePolicy, QSplitter, QTabBar, QTextEdit, QTreeWidget,
    QStyle, QStyledItemDelegate, QStyleOptionViewItem, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from core.finance import (
    FinanceLedger, catalog_order, cents, matches, money, read_catalog, search_amount, search_combinations, totals,
)
from ui.file_navigation import reveal_file


def button(text, callback, primary=False):
    widget = QPushButton(text)
    widget.setObjectName("PrimaryButton" if primary else "OutlineButton")
    widget.setMinimumHeight(36)
    widget.clicked.connect(callback)
    return widget


def label(text, name="HelperText"):
    widget = QLabel(text)
    widget.setObjectName(name)
    widget.setTextFormat(Qt.PlainText)
    widget.setWordWrap(True)
    return widget


def panel():
    frame = QFrame()
    frame.setObjectName("TopPanel")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(18, 14, 18, 14)
    layout.setSpacing(10)
    return frame, layout


STATUS_COLUMN = 5
STATUS_ROLE = Qt.UserRole + 2
FINANCE_STATUSES = {
    "未到账": ("#A32232", "#FFE8EB", "#F5BCC5"),
    "未归还": ("#785200", "#FFF0BE", "#EFD17B"),
    "已归还": ("#176140", "#E6F6EC", "#B8E1C7"),
}


def set_finance_status(item, status, dates=()):
    item.setText(STATUS_COLUMN, " · ".join((status, *dates)))
    item.setData(STATUS_COLUMN, STATUS_ROLE, (status, dates))


class FinanceStatusDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        data = index.data(STATUS_ROLE)
        if data:
            row_height = option.fontMetrics.height()
            size.setHeight(max(size.height(), max(row_height + 8, len(data[1]) * row_height) + 8))
        return size

    def paint(self, painter, option, index):
        data = index.data(STATUS_ROLE)
        if not data:
            super().paint(painter, option, index)
            return

        status, dates = data
        foreground, background, border = map(QColor, FINANCE_STATUSES[status])
        item = QStyleOptionViewItem(option)
        self.initStyleOption(item, index)
        item.text = ""
        item.widget.style().drawControl(QStyle.CE_ItemViewItem, item, painter, item.widget)

        painter.save()
        painter.setClipRect(item.rect, Qt.IntersectClip)
        painter.setRenderHint(QPainter.Antialiasing)
        font = QFont(item.font)
        font.setBold(True)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        height = metrics.height() + 8
        badge = QRect(item.rect.left() + 8, item.rect.top() + (item.rect.height() - height) // 2,
                      metrics.horizontalAdvance(status) + 37, height)
        painter.setPen(border)
        painter.setBrush(background)
        painter.drawRoundedRect(badge, 6, 6)

        center = QPoint(badge.left() + 15, badge.center().y())
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(foreground, 1.35, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawEllipse(center, 6, 6)
        if status == "未到账":
            painter.drawLine(center + QPoint(0, -3), center + QPoint(0, 0))
            painter.drawPoint(center + QPoint(0, 3))
        elif status == "未归还":
            painter.drawLine(center + QPoint(0, -3), center)
            painter.drawLine(center, center + QPoint(2, 1))
        else:
            painter.drawLine(center + QPoint(-3, 0), center + QPoint(-1, 2))
            painter.drawLine(center + QPoint(-1, 2), center + QPoint(3, -2))
        painter.drawText(badge.adjusted(27, 0, -7, 0), Qt.AlignVCenter | Qt.AlignLeft, status)

        painter.setFont(item.font)
        painter.setPen(item.palette.highlightedText().color() if item.state & QStyle.State_Selected
                       else item.palette.text().color())
        metrics = painter.fontMetrics()
        left = badge.right() + 12
        line = QRect(left, item.rect.top() + (item.rect.height() - len(dates) * metrics.height()) // 2,
                     max(0, item.rect.right() - left - 5), metrics.height())
        for date in dates:
            painter.drawText(line, Qt.AlignVCenter | Qt.AlignLeft, metrics.elidedText(date, Qt.ElideRight, line.width()))
            line.translate(0, line.height())
        painter.restore()


class FinanceWorker(QThread):
    result = Signal(object)
    failed = Signal(str)

    def __init__(self, operation, parent=None):
        super().__init__(parent)
        self.operation = operation

    def run(self):
        try:
            self.result.emit(self.operation(self.isInterruptionRequested))
        except Exception as exc:
            self.failed.emit(str(exc))


class FinanceDialog(QDialog):
    def __init__(self, parent, title):
        super().__init__(parent)
        self.setObjectName("FinanceDialog")
        self.setWindowTitle(title)
        self.setMinimumWidth(480)
        self.layout_box = QVBoxLayout(self)
        self.layout_box.setContentsMargins(20, 20, 20, 20)
        self.layout_box.setSpacing(12)

    def buttons(self):
        actions = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        actions.button(QDialogButtonBox.Ok).setText("保存")
        actions.button(QDialogButtonBox.Cancel).setText("取消")
        actions.button(QDialogButtonBox.Ok).setObjectName("PrimaryButton")
        actions.button(QDialogButtonBox.Cancel).setObjectName("OutlineButton")
        actions.accepted.connect(self.accept)
        actions.rejected.connect(self.reject)
        self.layout_box.addWidget(actions)
        return actions


class CombinationDialog(FinanceDialog):
    def __init__(self, page):
        super().__init__(page, "到账金额组合搜索")
        self.resize(960, 680)
        self.page = page
        self.worker = None
        self.groups = {}
        self.visible = page.visible_records()
        checked = page.checked & {inv.key for inv in self.visible}
        self.scope = [inv for inv in self.visible if inv.key in checked] if checked else self.visible
        self.layout_box.addWidget(label(
            f"搜索范围：{'当前勾选' if checked else '当前筛选'}的 {len(self.scope)} 张发票。"
            "整叠模式仅纳入完整选中的叠。结果不会自动标记到账。"))
        row = QHBoxLayout()
        self.mode = QComboBox()
        self.mode.addItems(["整叠匹配", "发票组合匹配"])
        self.target = QLineEdit()
        self.target.setPlaceholderText("到账金额（元，例如 1234.56）")
        self.run_button = button("开始搜索", self.start, True)
        self.cancel_button = button("取消计算", self.cancel)
        self.cancel_button.setEnabled(False)
        row.addWidget(self.mode)
        row.addWidget(self.target, 1)
        row.addWidget(self.run_button)
        row.addWidget(self.cancel_button)
        self.layout_box.addLayout(row)
        self.status = label("输入金额后开始。本地精确匹配，最多展示 50 组，每次计算最多 10 秒。", "AccentHint")
        self.layout_box.addWidget(self.status)
        self.results = QTreeWidget()
        self.results.setHeaderLabels(["组合 / 发票", "提交负责人", "日期 / 叠", "实际报销人", "金额（元）"])
        self.results.setAlternatingRowColors(True)
        self.results.header().setSectionResizeMode(0, QHeaderView.Stretch)
        for col, width in ((1, 110), (2, 190), (3, 110), (4, 110)):
            self.results.setColumnWidth(col, width)
        self.layout_box.addWidget(self.results, 1)
        self.select_button = button("选中此组合并返回", self.choose, True)
        self.select_button.setEnabled(False)
        self.results.itemSelectionChanged.connect(self.update_select)
        bottom = QHBoxLayout()
        bottom.addStretch()
        bottom.addWidget(self.select_button)
        bottom.addWidget(button("关闭", self.reject))
        self.layout_box.addLayout(bottom)

    def start(self):
        try:
            target = cents(self.target.text().strip())
            if target <= 0:
                raise ValueError("请输入大于零的到账金额")
            self.groups = {}
            if self.mode.currentIndex() == 0:
                grouped = defaultdict(list)
                all_keys = defaultdict(set)
                for inv in self.page.records:
                    all_keys[inv.stack_key].add(inv.key)
                for inv in self.scope:
                    grouped[inv.stack_key].append(inv)
                for key, invoices in grouped.items():
                    if {inv.key for inv in invoices} == all_keys[key]:
                        self.groups[key] = invoices
            else:
                self.groups = {inv.key: [inv] for inv in self.scope}
            if not self.groups:
                raise ValueError("当前范围没有完整的叠；请勾选完整叠，或改用发票组合匹配")
            candidates = []
            for key, invoices in self.groups.items():
                if any(inv.amount is None or inv.amount <= 0 for inv in invoices):
                    raise ValueError("范围内有未知、零或负金额，请核对后缩小范围；本次不会静默排除这些发票")
                candidates.append((key, sum(inv.amount for inv in invoices)))
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        self.results.clear()
        self.select_button.setEnabled(False)
        self.status.setText(f"正在搜索 {len(candidates)} 个候选，目标 ¥{money(target)}…")
        self.run_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.mode.setEnabled(False)
        self.target.setEnabled(False)
        self.worker = FinanceWorker(lambda cancel: search_combinations(candidates, target, cancel), self)
        self.worker.result.connect(self.show_result)
        self.worker.failed.connect(lambda error: self.status.setText(f"搜索失败：{error}"))
        self.worker.finished.connect(self.finished_search)
        self.worker.start()

    def cancel(self):
        if self.worker:
            self.worker.requestInterruption()
            self.status.setText("正在取消…")

    def finished_search(self):
        self.run_button.setEnabled(True)
        self.cancel_button.setEnabled(False)
        self.mode.setEnabled(True)
        self.target.setEnabled(True)

    def show_result(self, result):
        if result.complete:
            summary = f"完整搜索结束，找到 {len(result.combinations)} 组精确匹配。"
            if not result.combinations:
                summary = "完整搜索结束，当前范围无精确匹配。"
        else:
            summary = f"{result.reason}；已找到 {len(result.combinations)} 组，不能据此判断无解或唯一解。"
        self.status.setText(summary)
        for index, combination in enumerate(result.combinations, 1):
            invoices = [inv for key in combination for inv in self.groups[key]]
            top = QTreeWidgetItem(self.results, [f"组合 {index} · {len(invoices)} 张 / "
                                                f"{len({inv.stack_key for inv in invoices})} 叠", "", "", "",
                                                money(sum(inv.amount for inv in invoices))])
            top.setData(0, Qt.UserRole, [inv.key for inv in invoices])
            top.setTextAlignment(4, Qt.AlignRight | Qt.AlignVCenter)
            for inv in invoices:
                child = QTreeWidgetItem(top, [inv.number or inv.name, self.page.ledger.owner(inv),
                                             f"{inv.date} / {inv.stack_name}", inv.reimburser, money(inv.amount)])
                child.setTextAlignment(4, Qt.AlignRight | Qt.AlignVCenter)
                child.setToolTip(0, inv.projects + "\n" + str(inv.state_path))
        if self.results.topLevelItemCount():
            self.results.topLevelItem(0).setExpanded(True)

    def update_select(self):
        self.select_button.setEnabled(bool(self.results.selectedItems()) and not (
            self.worker and self.worker.isRunning()))

    def choose(self):
        item = self.results.currentItem()
        if item is None:
            return
        while item.parent():
            item = item.parent()
        self.page.checked = set(item.data(0, Qt.UserRole))
        self.page.render()
        for key in self.page.checked:
            leaf = self.page.leaves.get(key)
            ancestor = leaf.parent() if leaf else None
            while ancestor:
                ancestor.setExpanded(True)
                ancestor = ancestor.parent()
        if self.page.checked:
            self.page.tree.scrollToItem(self.page.leaves[next(iter(self.page.checked))])
        self.accept()

    def done(self, result):
        if self.worker and self.worker.isRunning():
            self.worker.requestInterruption()
            self.worker.wait()
        super().done(result)


class FinancePage(QWidget):
    directory_loaded = Signal(str)
    TASKS = (("received", "待学校打款"), ("returned", "待归还"),
             ("special", "特殊待处理"), ("all", "全部记录"))

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("FinancePage")
        self.records = []
        self.ledger = None
        self.root = None
        self.checked = set()
        self.warnings = []
        self.worker = None
        self.leaves = {}
        self._rendering = False
        self._filters_before = None
        self.task = "received"
        self.active_recipient = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(12)

        header, box = panel()
        box.setContentsMargins(22, 18, 22, 18)
        box.setSpacing(6)
        row = QHBoxLayout()
        row.addWidget(label("财务分析", "PageTitle"))
        row.addStretch()
        self.match_button = button("到账金额匹配", self.search)
        self.open_button = button("打开财务目录", self.open_directory, True)
        self.refresh_button = button("目录工具", lambda: None)
        for widget in (self.match_button, self.open_button, self.refresh_button):
            widget.setFixedHeight(40)
            row.addWidget(widget)
        directory_menu = QMenu(self)
        directory_menu.addAction("刷新目录", self.refresh)
        self.warning_button = directory_menu.addAction("导入提示（0）", self.show_warnings)
        directory_menu.addSeparator()
        directory_menu.addAction("管理标签", self.manage_tags)
        self.refresh_button.setMenu(directory_menu)
        self.refresh_button.setEnabled(False)
        box.addLayout(row)
        self.path_label = label("打开财务目录，按收款、归还和特殊事项处理发票。", "PageSubtitle")
        self.path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        box.addWidget(self.path_label)
        outer.addWidget(header)

        self.tabs = QTabBar()
        self.tabs.setObjectName("FinanceTasks")
        self.tabs.setExpanding(False)
        self.tabs.setDrawBase(False)
        for key, title in self.TASKS:
            self.tabs.addTab(title + "  0")
        self.tabs.currentChanged.connect(self.switch_task)
        outer.addWidget(self.tabs)

        controls, box = panel()
        controls.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        self.controls = controls
        row = QHBoxLayout()
        row.setSpacing(8)
        task_info = QVBoxLayout()
        task_info.setSpacing(3)
        self.task_summary = label("先打开目录，再选择要处理的任务", "SectionTitle")
        task_info.addWidget(self.task_summary)
        self.task_hint = label("")
        task_info.addWidget(self.task_hint)
        row.addLayout(task_info, 1)
        self.search_field = QComboBox()
        self.search_field.setObjectName("FinanceFilterField")
        self.search_field.setProperty("searchField", True)
        self.search_field.setAccessibleName("搜索字段")
        self.search_field.setToolTip("选择要搜索的字段。自动模式将单独输入的金额按单张发票金额匹配。")
        self.search_field.setFixedSize(108, 38)
        search_choices = QListView()
        search_choices.setObjectName("FinanceSearchChoices")
        search_choices.setMinimumWidth(122)
        search_choices.setUniformItemSizes(True)
        self.search_field.setView(search_choices)
        for key, title in (("auto", "自动"), ("amount", "金额"), ("text", "文本"),
                           ("filename", "文件名"), ("note", "备注"), ("number", "发票号")):
            self.search_field.addItem(title, key)
            self.search_field.setItemData(self.search_field.count() - 1, QSize(0, 32), Qt.SizeHintRole)
        row.addWidget(self.search_field)
        self.keyword = QLineEdit()
        self.keyword.setClearButtonEnabled(True)
        self.keyword.setMinimumWidth(200)
        self.keyword.setPlaceholderText("搜索金额、发票号或报销人…")
        self.keyword.setToolTip("金额按单张发票精确匹配，例如 48 或 48.00。\n"
                                "文本、文件名、备注和发票号支持包含匹配。")
        self.search_field.currentIndexChanged.connect(self.search_field_changed)
        self.keyword.textChanged.connect(lambda: self.apply_filters(keyword=True))
        row.addWidget(self.keyword, 1)
        self.filters = {}
        titles = {"owner": "提交负责人", "reimburser": "实际报销人", "date_value": "日期", "stack": "叠",
                  "tag": "标签", "received": "学校打款", "returned": "归还情况"}
        for key in titles:
            combo = QComboBox()
            combo.setObjectName("FinanceFilterField")
            combo.setMinimumWidth(100)
            combo.setFixedHeight(34)
            combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            combo.addItem("全部", "")
            if key in ("received", "returned"):
                combo.addItem("已到账" if key == "received" else "已归还", "yes")
                combo.addItem("未到账" if key == "received" else "未归还", "no")
            combo.currentTextChanged.connect(combo.setToolTip)
            combo.currentIndexChanged.connect(self.apply_filters)
            self.filters[key] = combo
        self.filter_button = button("筛选", self.toggle_filters)
        self.filter_button.setObjectName("FinanceFilterToggle")
        self.filter_button.setCheckable(True)
        self.filter_button.setMinimumWidth(84)
        icon_dir = Path(__file__).resolve().parent.parent / "assets" / "icons"
        toggle_icon = QIcon(str(icon_dir / "chevron-down.svg"))
        toggle_icon.addFile(str(icon_dir / "chevron-up.svg"), mode=QIcon.Normal, state=QIcon.On)
        self.filter_button.setIcon(toggle_icon)
        self.filter_button.setIconSize(QSize(12, 8))
        row.addWidget(self.filter_button)
        self.clear_button = button("清除筛选", self.clear_filters)
        self.clear_button.setObjectName("GhostButton")
        row.addWidget(self.clear_button)
        box.addLayout(row)

        self.filters_panel = QFrame()
        self.filters_panel.setObjectName("FinanceFilters")
        self.filters_panel.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        advanced = QVBoxLayout(self.filters_panel)
        advanced.setContentsMargins(12, 10, 12, 10)
        advanced.setSpacing(8)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        for column in range(4):
            grid.setColumnStretch(column, 1)
        for i, key in enumerate(("owner", "reimburser", "date_value", "stack", "received", "returned", "tag")):
            field = QHBoxLayout()
            field.setSpacing(8)
            caption = label(titles[key], "FinanceFilterLabel")
            caption.setWordWrap(False)
            caption.setMinimumWidth(60 if i % 4 < 2 else 26)
            caption.setBuddy(self.filters[key])
            field.addWidget(caption)
            field.addWidget(self.filters[key], 1)
            if key == "tag":
                field.addWidget(button("多标签…", self.filter_tags))
            grid.addLayout(field, i // 4, i % 4, 1, 2 if key == "tag" else 1)
        advanced.addLayout(grid)
        row = QHBoxLayout()
        row.setSpacing(12)
        self.special_filter = QCheckBox("仅特殊待处理")
        self.special_filter.toggled.connect(self.apply_filters)
        row.addWidget(self.special_filter)
        self.include_advance = QCheckBox("包含未到账发票（垫付）")
        self.include_advance.toggled.connect(self.apply_filters)
        row.addWidget(self.include_advance)
        row.addStretch()
        row.addWidget(button("取消", self.cancel_filters))
        row.addWidget(button("应用筛选", self.confirm_filters, primary=True))
        advanced.addLayout(row)
        self.filters_panel.hide()
        box.addWidget(self.filters_panel)
        outer.addWidget(controls)

        self.workspace = QSplitter(Qt.Horizontal)
        self.workspace.setObjectName("FinanceSplit")
        self.workspace.setChildrenCollapsible(False)
        self.workspace.setHandleWidth(12)
        recipients_panel, box = panel()
        box.addWidget(label("实际报销人", "SectionTitle"))
        self.recipient_list = QTreeWidget()
        self.recipient_list.setObjectName("FinanceRecipients")
        self.recipient_list.setHeaderLabels(["姓名", "张数", "金额（元）"])
        self.recipient_list.setRootIsDecorated(False)
        self.recipient_list.setUniformRowHeights(True)
        self.recipient_list.setAlternatingRowColors(False)
        self.recipient_list.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.recipient_list.header().setStretchLastSection(False)
        self.recipient_list.setColumnWidth(1, 42)
        self.recipient_list.setColumnWidth(2, 95)
        self.recipient_list.setMinimumWidth(220)
        self.recipient_list.currentItemChanged.connect(self.recipient_changed)
        box.addWidget(self.recipient_list, 1)
        box.addWidget(label("选人查看费用；选择“全部”可跨人处理。"))
        self.workspace.addWidget(recipients_panel)

        invoices_panel, box = panel()
        heading = QHBoxLayout()
        self.scope_label = label("发票明细", "SectionTitle")
        heading.addWidget(self.scope_label, 1)
        self.check_button = button("全选", self.toggle_all)
        self.check_button.setObjectName("GhostButton")
        heading.addWidget(self.check_button)
        box.addLayout(heading)
        self.tree = QTreeWidget()
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.setAlternatingRowColors(True)
        self.tree.setItemDelegateForColumn(STATUS_COLUMN, FinanceStatusDelegate(self.tree))
        self.tree.setMinimumHeight(80)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionsMovable(True)
        self.tree.itemChanged.connect(self.item_changed)
        self.tree.itemDoubleClicked.connect(self.details)
        box.addWidget(self.tree, 1)
        self.amount_label = label("")
        box.addWidget(self.amount_label)
        self.workspace.addWidget(invoices_panel)
        self.workspace.setStretchFactor(0, 0)
        self.workspace.setStretchFactor(1, 1)
        self.workspace.setSizes([245, 850])
        outer.addWidget(self.workspace, 1)

        self.footer, box = panel()
        row = QHBoxLayout()
        self.stats_label = label("勾选发票后执行记账", "SectionTitle")
        row.addWidget(self.stats_label, 1)
        self.action_date_label = label("到账日期")
        self.action_date = QDateEdit(QDate.currentDate())
        self.action_date.setDisplayFormat("yyyy-MM-dd")
        self.action_date.setCalendarPopup(True)
        self.action_date.setFixedWidth(140)
        row.addWidget(self.action_date_label)
        row.addWidget(self.action_date)
        self.more_button = button("更多操作", lambda: None)
        menu = QMenu(self)
        self.edit_buttons = []
        for title, callback in (("添加标签", lambda: self.edit_tags(False)),
                                ("移除标签", lambda: self.edit_tags(True)),
                                ("记账 / 修改日期 / 撤销标记", self.edit_status),
                                ("特殊待处理 / 处理备注", self.edit_special),
                                ("修改提交负责人", self.edit_owner),
                                ("查看发票明细", self.details)):
            self.edit_buttons.append(menu.addAction(title, callback))
        menu.addSeparator()
        self.undo_button = menu.addAction("撤销上次财务修改（Ctrl+Z）", self.undo)
        self.more_button.setMenu(menu)
        self.primary_action = button("标记学校已打款", self.quick_action, True)
        row.addWidget(self.more_button)
        row.addWidget(self.primary_action)
        box.addLayout(row)
        outer.addWidget(self.footer)
        self.notice = label("财务记录自动保存在所选目录。")
        outer.addWidget(self.notice)
        self.render()

    def task_matches(self, inv, task=None):
        entry = self.ledger.entry(inv.key)
        task = task or self.task
        if task == "received":
            return not entry.get("received")
        if task == "returned":
            return not entry.get("returned") and (bool(entry.get("received")) or self.advance_enabled())
        if task == "special":
            return bool(entry.get("special"))
        return True

    def switch_task(self, index):
        self.close_filters()
        self.task = self.TASKS[index][0]
        self.checked.clear()
        self.active_recipient = None
        self._rendering = True
        for key in ("received", "returned"):
            self.filters[key].setCurrentIndex(0)
        self.special_filter.setChecked(False)
        self._rendering = False
        self.render()

    def toggle_filters(self):
        if self._filters_before is not None:
            self.cancel_filters()
            return
        self._filters_before = self.filter_values()
        self.filters_panel.show()
        self.update_filter_button()

    def filter_values(self):
        if self._filters_before is not None:
            return self._filters_before
        return {**{key: combo.currentData() or "" for key, combo in self.filters.items()},
                "special": self.special_filter.isChecked(), "advance": self.include_advance.isChecked()}

    def advance_enabled(self):
        if self._filters_before is not None:
            return self._filters_before["advance"]
        return self.include_advance.isChecked()

    def close_filters(self, apply=False):
        before = self._filters_before
        if before is None:
            return
        if not apply:
            for key, combo in self.filters.items():
                combo.setCurrentIndex(max(0, combo.findData(before[key])))
            self.special_filter.setChecked(before["special"])
            self.include_advance.setChecked(before["advance"])
        self._filters_before = None
        self.filters_panel.hide()

    def cancel_filters(self):
        self.close_filters()
        self.update_filter_button()

    def confirm_filters(self):
        self.close_filters(apply=True)
        self.render()

    def recipient_changed(self, item, previous=None):
        if self._rendering or item is None:
            return
        self.active_recipient = item.data(0, Qt.UserRole)
        self.render()

    def toggle_all(self):
        keys = {inv.key for inv in self.visible_records()}
        if keys and keys <= self.checked:
            self.uncheck_all()
        else:
            self.check_all()

    def quick_action(self):
        if not self.checked:
            return
        if self.task in ("received", "returned"):
            # Commit only visible, explicitly checked records; already-completed
            # dates are changed through the secondary edit dialog, never here.
            keys = {inv.key for inv in self.visible_records()}
            self.checked &= keys
            count = len(self.checked)
            day = self.action_date.date().toString(Qt.ISODate)
            if self.commit(**{self.task: day}):
                verb = "学校已打款" if self.task == "received" else "已归还"
                self.notice.setText(f"已保存：{count} 张发票标记{verb}，日期 {day}；可从更多操作撤销。")
        elif self.task == "special":
            self.edit_special()
        else:
            self.edit_status()

    def open_directory(self):
        chosen = QFileDialog.getExistingDirectory(self, "选择财务根目录", str(self.root or Path.home()))
        if chosen:
            self.load_directory(Path(chosen))

    def refresh(self):
        if self.root:
            self.load_directory(self.root)

    def load_directory(self, root):
        if self.worker and self.worker.isRunning():
            return
        self.open_button.setEnabled(False)
        self.refresh_button.setEnabled(False)
        self.set_busy(True)
        self.notice.setText("正在递归读取发票及财务记录…")

        def operation(cancel):
            if not root.is_dir():
                raise FileNotFoundError(f"财务目录不存在：{root}")
            ledger = FinanceLedger(root)
            records, warnings = read_catalog(root, cancel)
            return root.resolve(), ledger, records, warnings

        self.worker = FinanceWorker(operation, self)
        self.worker.result.connect(self.loaded)
        self.worker.failed.connect(lambda error: self.show_error("读取失败", error))
        self.worker.finished.connect(self.load_finished)
        self.worker.start()

    def set_busy(self, busy):
        self.workspace.setEnabled(not busy)
        self.controls.setEnabled(not busy)
        self.tabs.setEnabled(not busy)
        self.footer.setEnabled(not busy)
        self.match_button.setEnabled(not busy and bool(self.records))
        self.filters_panel.setEnabled(not busy)
        self.tree.setEnabled(not busy)
        for widget in self.filters.values():
            widget.setEnabled(not busy)
        self.keyword.setEnabled(not busy)
        self.special_filter.setEnabled(not busy)
        for widget in self.edit_buttons:
            widget.setEnabled(not busy and bool(self.checked))
        self.undo_button.setEnabled(not busy and bool(self.ledger and self.ledger.undo_stack))

    def load_finished(self):
        self.open_button.setEnabled(True)
        self.refresh_button.setEnabled(self.root is not None)
        self.set_busy(False)

    def loaded(self, result):
        self.root, self.ledger, self.records, self.warnings = result
        self.checked.clear()
        keys = {inv.key for inv in self.records}
        orphans = set(self.ledger.data["invoices"]) - keys
        if orphans:
            self.warnings.append(f"有 {len(orphans)} 条财务记录未找到对应发票，已保留记录，请检查来源是否移动或删除。")
        hints = [inv for inv in self.records if any(word in inv.state_path.parent.name for word in ("到账", "归还"))
                 and not self.ledger.entry(inv.key)]
        if hints:
            self.warnings.append("部分目录名包含到账／归还字样，未自动导入状态。请核对后勾选发票，通过“记账 / 日期”标记。")
        self.path_label.setText(str(self.root))
        self.open_button.setText("切换目录")
        self.open_button.setObjectName("OutlineButton")
        self.open_button.style().unpolish(self.open_button)
        self.open_button.style().polish(self.open_button)
        self.path_label.setToolTip(str(self.root))
        self.populate_filters()
        self.notice.setText("财务记录自动保存；可在更多操作中撤销本次修改。")
        self.notice.setToolTip("保存位置：" + str(self.ledger.path))
        self.render()
        self.directory_loaded.emit(str(self.root))

    def populate_filters(self):
        if not self.ledger:
            return
        self.cancel_filters()
        choices = {
            "owner": sorted({self.ledger.owner(inv) for inv in self.records}),
            "reimburser": sorted({inv.reimburser or "未填写" for inv in self.records}),
            "date_value": sorted({inv.date for inv in self.records}),
            "tag": sorted({tag for inv in self.records for tag in self.ledger.entry(inv.key).get("tags", [])}),
        }
        for key, values in choices.items():
            combo = self.filters[key]
            current = combo.currentData()
            combo.blockSignals(True)
            title = combo.itemText(0)
            combo.clear()
            combo.addItem(title, "")
            for value in values:
                combo.addItem(value, value)
            if key == "tag" and isinstance(current, (tuple, list)):
                combo.addItem("任一标签：" + "、".join(current), current)
            combo.setCurrentIndex(max(0, combo.findData(current)))
            combo.blockSignals(False)
            combo.setToolTip(combo.currentText())
        combo = self.filters["stack"]
        current = combo.currentData()
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("全部", "")
        seen = set()
        for inv in sorted(self.records, key=lambda inv: catalog_order(inv, self.ledger.owner(inv))):
            if inv.stack_key not in seen:
                number, _, folder = inv.stack_name.partition(" · ")
                title = f"{number} / {self.ledger.owner(inv)} / {inv.date}"
                if folder:
                    title += f" · {folder}"
                combo.addItem(title, inv.stack_key)
                seen.add(inv.stack_key)
        combo.setCurrentIndex(max(0, combo.findData(current)))
        combo.blockSignals(False)
        combo.setToolTip(combo.currentText())

    def task_records(self):
        if not self.ledger:
            return []
        filters = {key: value for key, value in self.filter_values().items() if key != "advance"}
        keyword = self.keyword.text()
        search_field = self.search_field.currentData()
        return [inv for inv in self.records if self.task_matches(inv) and matches(
            inv, self.ledger, keyword, search_field=search_field, **filters)]

    def visible_records(self):
        return [inv for inv in self.task_records() if self.active_recipient is None or
                (inv.reimburser or "未填写") == self.active_recipient]

    def apply_filters(self, *_, keyword=False):
        if not self._rendering and (keyword or self._filters_before is None):
            self.render()

    def search_field_changed(self):
        field = self.search_field.currentData()
        if field == "auto":
            placeholder = "搜索金额、发票号或报销人…"
        elif field == "amount":
            placeholder = "输入单张发票金额，如 48.00"
        else:
            placeholder = f"搜索{self.search_field.currentText()}…"
        self.keyword.setPlaceholderText(placeholder)
        self.apply_filters(keyword=True)

    def clear_filters(self):
        self.close_filters()
        self._rendering = True
        self.keyword.clear()
        self.search_field.setCurrentIndex(0)
        for combo in self.filters.values():
            combo.setCurrentIndex(0)
        self.special_filter.setChecked(False)
        self.active_recipient = None
        self.include_advance.setChecked(False)
        self._rendering = False
        self.render()

    def show_special(self):
        self.tabs.setCurrentIndex(2)

    def filter_tags(self):
        if not self.ledger:
            return
        tags = sorted({tag for inv in self.records for tag in self.ledger.entry(inv.key).get("tags", [])})
        dialog = FinanceDialog(self, "多标签筛选")
        dialog.layout_box.addWidget(label("显示至少包含一个所选标签的发票；同一发票在合计中只计算一次。"))
        tree = QTreeWidget()
        tree.setHeaderLabels(["选择标签（任一匹配）"])
        current = self.filters["tag"].currentData()
        selected = {current} if isinstance(current, str) else set(current or ())
        for tag in tags:
            item = QTreeWidgetItem(tree, [tag])
            item.setCheckState(0, Qt.Checked if tag in selected else Qt.Unchecked)
        dialog.layout_box.addWidget(tree)
        dialog.buttons()
        if dialog.exec() == QDialog.Accepted:
            values = tuple(tree.topLevelItem(i).text(0) for i in range(tree.topLevelItemCount())
                           if tree.topLevelItem(i).checkState(0) == Qt.Checked)
            combo = self.filters["tag"]
            if values:
                combo.addItem("任一标签：" + "、".join(values), values)
                combo.setCurrentIndex(combo.count() - 1)
            else:
                combo.setCurrentIndex(0)

    def manage_tags(self):
        if not self.ledger:
            return
        tags = sorted({tag for entry in self.ledger.data["invoices"].values() for tag in entry.get("tags", [])})
        if not tags:
            self.notice.setText("请先勾选发票，通过“添加标签”创建标签。")
            return
        dialog = FinanceDialog(self, "管理标签")
        dialog.layout_box.addWidget(label("作用于当前财务目录中使用此标签的全部记录，包括当前筛选之外的发票；可通过撤销恢复。"))
        old = QComboBox()
        old.addItems(tags)
        mode = QComboBox()
        mode.addItems(["重命名标签", "删除标签"])
        edit = QLineEdit()
        edit.setPlaceholderText("新标签名称")
        mode.currentIndexChanged.connect(lambda index: edit.setEnabled(index == 0))
        for widget in (old, mode, edit):
            dialog.layout_box.addWidget(widget)
        dialog.buttons()
        if dialog.exec() != QDialog.Accepted:
            return
        new = edit.text().strip()
        if mode.currentIndex() == 0 and (not new or "," in new or "，" in new):
            self.notice.setText("重命名未应用：请输入单个非空标签名。")
            return
        keys = [key for key, entry in self.ledger.data["invoices"].items() if old.currentText() in entry.get("tags", [])]
        try:
            self.ledger.update(keys, **({"remove_tags": {old.currentText()}} if mode.currentIndex()
                                        else {"rename_tag": (old.currentText(), new)}))
        except (OSError, ValueError) as exc:
            self.show_error("标签保存失败", str(exc))
            return
        self.populate_filters()
        self.render()

    def configure_table(self):
        if self.task == "all":
            headers = ["人员 / 日期 / 叠 / 发票", "金额（元）", "实际报销人", "项目", "标签",
                       "状态", "特殊待处理 / 备注", "发票号码"]
            order = [0, 1, 2, STATUS_COLUMN, 3, 4, 6, 7]
            shown = set(range(len(headers)))
            widths = [260, 100, 100, 170, 110, 245, 180, 190]
        else:
            headers = ["项目 / 发票", "金额（元）", "实际报销人", "提交负责人", "日期与叠",
                       "学校到账日", "待处理原因 / 备注", "发票号码"]
            order = [0, 2, 3, 4, 1, 5, 6, 7]
            shown = {0, 1, 2, 3, 4}
            if self.active_recipient is not None:
                shown.discard(2)
            if self.task == "returned":
                shown.add(5)
            if self.task == "special":
                shown.add(6)
            widths = [190, 95, 90, 90, 175, 115, 220, 190]
        self.tree.setHeaderLabels(headers)
        self.tree.setRootIsDecorated(self.task == "all")
        self.tree.setUniformRowHeights(self.task != "all")
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.Interactive if self.task == "all" else QHeaderView.Stretch)
        for target, logical in enumerate(order):
            header.moveSection(header.visualIndex(logical), target)
        for column, width in enumerate(widths):
            self.tree.setColumnHidden(column, column not in shown)
            self.tree.setColumnWidth(column, width)
        self.tree.setColumnWidth(0, max(widths[0], self.tree.columnWidth(0)))

    def render(self):
        self._rendering = True
        scoped = self.task_records()
        people = defaultdict(list)
        for inv in scoped:
            people[inv.reimburser or "未填写"].append(inv)
        if self.active_recipient not in people:
            self.active_recipient = None
        recipient_rows = [(None, scoped)] + sorted(people.items())
        existing_people = [self.recipient_list.topLevelItem(i).data(0, Qt.UserRole)
                           for i in range(self.recipient_list.topLevelItemCount())]
        rebuild_recipients = existing_people != [person for person, _ in recipient_rows]
        scroll_position = self.recipient_list.verticalScrollBar().value()
        if rebuild_recipients:
            self.recipient_list.clear()
        for row, (person, invoices) in enumerate(recipient_rows):
            stats = totals(invoices, self.ledger) if self.ledger else {"amount": 0, "unknown": 0}
            # Keep existing rows on selection so Qt retains the clicked item,
            # its highlight and its position in the scrolled list.
            item = (QTreeWidgetItem(self.recipient_list) if rebuild_recipients
                    else self.recipient_list.topLevelItem(row))
            for column, value in enumerate([person or "全部", str(len(invoices)),
                    money(stats["amount"]) + (" +未知" if stats["unknown"] else "")]):
                item.setText(column, value)
            item.setData(0, Qt.UserRole, person)
            item.setTextAlignment(2, Qt.AlignRight | Qt.AlignVCenter)
            item.setToolTip(0, (person or "全部实际报销人") + f" · {len(invoices)} 张")
            if person == self.active_recipient and self.recipient_list.currentItem() is not item:
                self.recipient_list.setCurrentItem(item)
        if rebuild_recipients:
            self.recipient_list.doItemsLayout()
            self.recipient_list.verticalScrollBar().setValue(scroll_position)
        expanded = set()
        def remember(item):
            if item.isExpanded():
                expanded.add(item.data(0, Qt.UserRole + 1))
            for i in range(item.childCount()):
                remember(item.child(i))
        for i in range(self.tree.topLevelItemCount()):
            remember(self.tree.topLevelItem(i))
        self.tree.clear()
        self.leaves = {}
        visible = self.visible_records()
        self.checked &= {inv.key for inv in visible}
        self.configure_table()
        groups = {}
        group_invoices = defaultdict(list)
        for inv in sorted(visible, key=lambda inv: catalog_order(inv, self.ledger.owner(inv))):
            owner = self.ledger.owner(inv)
            parent = self.tree.invisibleRootItem()
            if self.task == "all":
                for group_key, title in (((owner,), owner), ((owner, inv.date), inv.date),
                                         ((owner, inv.date, inv.stack_key), inv.stack_name)):
                    if group_key not in groups:
                        item = QTreeWidgetItem(parent, [title])
                        item.setData(0, Qt.UserRole + 1, group_key)
                        item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                        item.setExpanded(group_key in expanded or len(group_key) == 1)
                        groups[group_key] = item
                    parent = groups[group_key]
                    group_invoices[group_key].append(inv)
            entry = self.ledger.entry(inv.key)
            if self.task == "all":
                name, column3, column4 = inv.name, inv.projects, "、".join(entry.get("tags", []))
            else:
                name, column3 = inv.projects or inv.name, owner
                column4 = inv.date + " · " + inv.stack_name.split(" · ")[0]
            values = [name, money(inv.amount) if inv.amount is not None else "未知", inv.reimburser or "未填写",
                      column3, column4, entry.get("received") or "未到账",
                      ("待处理 · " if entry.get("special") else "") + (entry.get("note") or ""), inv.number]
            leaf = QTreeWidgetItem(parent, values)
            leaf.setData(0, Qt.UserRole, inv.key)
            leaf.setFlags(leaf.flags() | Qt.ItemIsUserCheckable)
            leaf.setCheckState(0, Qt.Checked if inv.key in self.checked else Qt.Unchecked)
            leaf.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
            if self.task == "all":
                received, returned = entry.get("received"), entry.get("returned")
                if received:
                    dates = (f"到账 {received}",)
                    if returned:
                        dates += (f"归还 {returned}",)
                    set_finance_status(leaf, "已归还" if returned else "未归还", dates)
                else:
                    set_finance_status(leaf, "未到账", (f"已垫付 {returned}",) if returned else ())
            for column in range(leaf.columnCount()):
                leaf.setToolTip(column, leaf.text(column) + "\n" + "\n".join(inv.sources))
            self.leaves[inv.key] = leaf
        for group_key, item in groups.items():
            invoices = group_invoices[group_key]
            keys = {inv.key for inv in invoices}
            count = len(keys & self.checked)
            item.setCheckState(0, Qt.Checked if count == len(keys) else Qt.PartiallyChecked if count else Qt.Unchecked)
            item.setData(0, Qt.UserRole, keys)
            stats = totals(invoices, self.ledger)
            item.setText(1, money(stats["amount"]) + (" +未知" if stats["unknown"] else ""))
            item.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
            item.setText(3, f"{stats['count']} 张 · {stats['stacks']} 叠")
            total = len(invoices)
            received = sum(bool(self.ledger.entry(inv.key).get("received")) for inv in invoices)
            returned = sum(bool(self.ledger.entry(inv.key).get("returned")) for inv in invoices)
            if received == 0:
                set_finance_status(item, "未到账", (f"已垫付 {returned}/{total}",) if returned else ())
            elif received == total and returned in (0, total):
                set_finance_status(item, "已归还" if returned else "未归还")
            else:
                item.setText(STATUS_COLUMN, f"到账 {received}/{total} · 归还 {returned}/{total}")
            item.setToolTip(STATUS_COLUMN, item.text(STATUS_COLUMN))
            if stats["special"]:
                item.setText(6, f"{stats['special']} 张待处理")
        if not visible:
            text = "当前任务没有符合条件的发票；可切换任务或清除筛选。" if self.ledger else "打开财务目录后，在这里核对并处理发票。"
            empty = QTreeWidgetItem(self.tree, [text])
            empty.setFlags(Qt.NoItemFlags)
        self._rendering = False
        self.update_summary()

    def item_changed(self, item, column):
        if self._rendering or column != 0:
            return
        value = item.data(0, Qt.UserRole)
        keys = {value} if isinstance(value, str) else set(value or [])
        if item.checkState(0) == Qt.Checked:
            self.checked |= keys
        else:
            self.checked -= keys
        # Recompute parent checks without rebuilding/scrolling the tree.
        self._rendering = True
        for key, leaf in self.leaves.items():
            leaf.setCheckState(0, Qt.Checked if key in self.checked else Qt.Unchecked)
        def update(item):
            value = item.data(0, Qt.UserRole)
            if isinstance(value, set):
                count = len(value & self.checked)
                item.setCheckState(0, Qt.Checked if count == len(value) else Qt.PartiallyChecked if count else Qt.Unchecked)
            for i in range(item.childCount()):
                update(item.child(i))
        for i in range(self.tree.topLevelItemCount()):
            update(self.tree.topLevelItem(i))
        self._rendering = False
        self.update_summary()

    def check_all(self):
        self.checked = {inv.key for inv in self.visible_records()}
        self.render()

    def uncheck_all(self):
        self.checked.clear()
        self.render()

    def update_summary(self):
        visible = self.visible_records()
        scoped = self.task_records()
        selected = [inv for inv in visible if inv.key in self.checked]
        names = dict(self.TASKS)
        for i, (task, title) in enumerate(self.TASKS):
            count = sum(bool(self.task_matches(inv, task)) for inv in self.records) if self.ledger else 0
            self.tabs.setTabText(i, f"{title}  {count}")
            self.tabs.setTabToolTip(i, "当前财务目录中的任务总数；下方显示当前搜索、标签和详细筛选的结果。")
        stats = totals(scoped, self.ledger) if self.ledger else None
        self.task_summary.setText(f"{len(scoped)} 张{names[self.task]} · ¥{money(stats['amount'])}" if stats else "打开目录，开始核对收付")
        hints = {"received": "核对学校来款，再标记到账；可用到账金额匹配查找发票。",
                 "returned": "仅显示学校已打款、尚未归还的发票。" if not self.advance_enabled() else "包含未到账费用，可用于记录先行垫付。",
                 "special": "按报销人跟进特殊事项，双击发票查看来源与备注。",
                 "all": "按人员、日期和叠查看全部记录，支持跨日期多选统计。"}
        if stats and stats["unknown"]:
            hints[self.task] += f" 另有 {stats['unknown']} 张金额未知，未计入合计。"
        hint = hints[self.task]
        query = self.keyword.text().strip()
        field = self.search_field.currentData()
        if query and field in ("auto", "amount"):
            amount = search_amount(query)
            if amount is not None:
                hint = f"单张金额等于 ¥{money(amount)}"
            elif field == "amount":
                hint = "请输入有效金额，如 48.00"
        self.task_hint.setText(hint)
        person_stats = totals(visible, self.ledger) if self.ledger else None
        self.scope_label.setText(f"{self.active_recipient or '全部报销人'} · {len(visible)} 张" +
                                 (f" · ¥{money(person_stats['amount'])}" if person_stats else ""))
        chosen = totals(selected, self.ledger) if self.ledger else None
        self.stats_label.setText(f"已选 {len(selected)} 张 · ¥{money(chosen['amount'])}" if selected else "勾选发票后执行操作")
        if chosen and chosen["unknown"]:
            self.stats_label.setText(self.stats_label.text() + f" + {chosen['unknown']} 张未知")
        self.amount_label.setText(
            f"{'勾选' if selected else '当前范围'}：已到账 ¥{money((chosen if selected else person_stats)['received'])}　"
            f"已归还 ¥{money((chosen if selected else person_stats)['returned'])}　"
            f"已到账未归还 ¥{money((chosen if selected else person_stats)['outstanding'])}" if person_stats else "")
        self.primary_action.setText({"received": "标记学校已打款", "returned": "标记已归还",
                                     "special": "处理特殊事项", "all": "记账 / 日期"}[self.task])
        self.primary_action.setEnabled(bool(selected))
        is_payment = self.task in ("received", "returned")
        self.action_date.setVisible(is_payment)
        self.action_date_label.setVisible(is_payment)
        self.action_date_label.setText("到账日期" if self.task == "received" else "归还日期")
        self.action_date.setEnabled(bool(selected))
        self.check_button.setText("取消全选" if visible and {inv.key for inv in visible} <= self.checked else "全选")
        self.check_button.setEnabled(bool(visible))
        self.include_advance.setVisible(self.task == "returned")
        self.update_filter_button()
        self.warning_button.setText(f"导入提示（{len(self.warnings)}）")
        self.warning_button.setEnabled(bool(self.warnings))
        self.refresh_button.setText(f"目录工具 · {len(self.warnings)}" if self.warnings else "目录工具")
        self.match_button.setEnabled(bool(self.records))
        for action in self.edit_buttons:
            action.setEnabled(bool(selected))
        self.undo_button.setEnabled(bool(self.ledger and self.ledger.undo_stack))

    def update_filter_button(self):
        count = sum(bool(value) for key, value in self.filter_values().items()
                    if key != "advance" or self.task == "returned")
        self.filter_button.setChecked(self._filters_before is not None)
        self.filter_button.setText(f"筛选 · {count}" if count else "筛选")
        self.clear_button.setVisible(bool(count or self.keyword.text().strip()) or self.active_recipient is not None)

    def commit(self, **changes):
        if not self.ledger or not self.checked:
            return
        try:
            self.ledger.update(self.checked, **changes)
        except (OSError, ValueError) as exc:
            self.show_error("保存失败，未应用修改", str(exc))
            return
        self.populate_filters()
        self.render()
        return True

    def edit_tags(self, remove=False):
        if not self.checked:
            return
        tags = sorted({tag for inv in self.records for tag in self.ledger.entry(inv.key).get("tags", [])})
        dialog = FinanceDialog(self, "移除标签" if remove else "添加标签")
        dialog.layout_box.addWidget(label(f"仅作用于勾选的 {len(self.checked)} 张发票；多个标签用中文或英文逗号分隔。"))
        edit = QLineEdit()
        edit.setPlaceholderText("例如：智能视觉组，比赛采购")
        dialog.layout_box.addWidget(edit)
        existing = QComboBox()
        existing.addItems(["选择已有标签…"] + tags)
        existing.activated.connect(lambda index: edit.setText(
            (edit.text().rstrip("，, ") + "，" if edit.text().strip() else "") + existing.itemText(index)) if index else None)
        dialog.layout_box.addWidget(existing)
        dialog.buttons()
        if dialog.exec() == QDialog.Accepted:
            values = {tag.strip() for tag in edit.text().replace("，", ",").split(",") if tag.strip()}
            if values:
                self.commit(**{"remove_tags" if remove else "add_tags": values})

    def edit_owner(self):
        if self.checked:
            text, ok = QInputDialog.getText(self, "设置提交负责人", f"修改勾选的 {len(self.checked)} 张发票的提交负责人：")
            if ok and text.strip():
                self.commit(owner=text.strip())

    def edit_status(self):
        if not self.checked:
            return
        dialog = FinanceDialog(self, "到账与归还记账")
        dialog.layout_box.addWidget(label(f"作用于勾选的 {len(self.checked)} 张发票。整张结清，两个状态分别记录，允许先归还后到账。"))
        controls = {}
        for key, title in (("received", "学校打款"), ("returned", "归还实际报销人")):
            row = QHBoxLayout()
            row.addWidget(label(title))
            mode = QComboBox()
            mode.addItems(["保持原状", "标记已完成", "撤销完成标记"])
            calendar = QDateEdit(QDate.currentDate())
            calendar.setDisplayFormat("yyyy-MM-dd")
            calendar.setCalendarPopup(True)
            calendar.setEnabled(False)
            mode.currentIndexChanged.connect(lambda index, widget=calendar: widget.setEnabled(index == 1))
            row.addWidget(mode)
            row.addWidget(calendar)
            dialog.layout_box.addLayout(row)
            controls[key] = mode, calendar
        dialog.buttons()
        if dialog.exec() == QDialog.Accepted:
            changes = {}
            for key, (mode, calendar) in controls.items():
                if mode.currentIndex():
                    changes[key] = calendar.date().toString(Qt.ISODate) if mode.currentIndex() == 1 else None
            if changes:
                self.commit(**changes)

    def edit_special(self):
        if not self.checked:
            return
        dialog = FinanceDialog(self, "特殊待处理发票")
        dialog.layout_box.addWidget(label(f"作用于勾选的 {len(self.checked)} 张发票。解除标记后可保留处理备注。"))
        flag = QCheckBox("标记为特殊待处理")
        flag.setChecked(True)
        dialog.layout_box.addWidget(flag)
        note = QTextEdit()
        note.setAcceptRichText(False)
        note.setPlaceholderText("填写财务要求、补充材料或处理进展…")
        note.setMaximumHeight(140)
        keep = QCheckBox("保留各发票现有备注，仅更改待处理标记")
        keep.setChecked(len(self.checked) != 1)
        if len(self.checked) == 1:
            entry = self.ledger.entry(next(iter(self.checked)))
            flag.setChecked(bool(entry.get("special")))
            note.setPlainText(entry.get("note") or "")
        note.setEnabled(not keep.isChecked())
        keep.toggled.connect(lambda checked: note.setEnabled(not checked))
        dialog.layout_box.addWidget(note)
        dialog.layout_box.addWidget(keep)
        dialog.buttons()
        if dialog.exec() == QDialog.Accepted:
            changes = {"special": flag.isChecked()}
            if not keep.isChecked():
                changes["note"] = note.toPlainText().strip()
            self.commit(**changes)

    def undo(self):
        if self.worker and self.worker.isRunning():
            return
        if self.ledger:
            try:
                self.ledger.undo()
                self.populate_filters()
                self.render()
            except (OSError, ValueError) as exc:
                self.show_error("撤销保存失败", str(exc))

    def details(self, *_):
        item = self.tree.currentItem()
        key = item.data(0, Qt.UserRole) if item else None
        inv = next((inv for inv in self.records if isinstance(key, str) and inv.key == key), None)
        if inv is None and len(self.checked) == 1:
            inv = next((inv for inv in self.records if inv.key in self.checked), None)
        if inv is None:
            self.notice.setText("请双击一张发票，或仅勾选一张发票后查看明细。")
            return
        entry = self.ledger.entry(inv.key)
        dialog = FinanceDialog(self, "发票明细与来源")
        dialog.resize(720, 570)
        text = QTextEdit()
        text.setReadOnly(True)
        text.setPlainText("\n".join([
            f"发票：{inv.name}", f"发票号码：{inv.number}", f"发票代码：{inv.code}",
            f"金额：{money(inv.amount) if inv.amount is not None else '未知'} 元",
            f"提交负责人：{self.ledger.owner(inv)}", f"实际报销人：{inv.reimburser or '未填写'}",
            f"日期：{inv.date}", f"叠：{inv.stack_name}", f"项目：{inv.projects}",
            f"标签：{'、'.join(entry.get('tags', []))}", f"学校到账日期：{entry.get('received') or '未到账'}",
            f"归还日期：{entry.get('returned') or '未归还'}", f"特殊待处理：{'是' if entry.get('special') else '否'}",
            f"处理备注：{entry.get('note') or ''}", "全部来源：", *inv.sources,
        ]))
        dialog.layout_box.addWidget(text)
        row = QHBoxLayout()
        row.addWidget(button("定位发票文件", lambda: self.reveal_invoice(inv, dialog)))
        row.addStretch()
        row.addWidget(button("关闭", dialog.accept))
        dialog.layout_box.addLayout(row)
        dialog.exec()

    def reveal_invoice(self, inv, dialog):
        try:
            path = inv.find_file()
            if path is None:
                raise FileNotFoundError(f"找不到「{inv.name}」。\n来源目录：{inv.state_path.parent}")
            reveal_file(path)
        except OSError as exc:
            QMessageBox.warning(dialog, "无法定位发票", str(exc))

    def search(self):
        if not self.visible_records():
            self.notice.setText("请先加载目录，并筛选出要搜索的发票。")
            return
        CombinationDialog(self).exec()

    def show_warnings(self):
        dialog = FinanceDialog(self, "导入提示与重复发票")
        dialog.resize(820, 520)
        text = QTextEdit()
        text.setReadOnly(True)
        text.setPlainText("\n\n".join(self.warnings))
        dialog.layout_box.addWidget(text)
        dialog.layout_box.addWidget(button("关闭", dialog.accept))
        dialog.exec()

    def show_error(self, title, error):
        self.notice.setText(f"{title}：{error}")
        QMessageBox.warning(self, title, error)

    def shutdown(self):
        if self.worker and self.worker.isRunning():
            self.worker.requestInterruption()
            self.worker.wait()
