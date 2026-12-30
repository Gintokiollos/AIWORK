"""Module 7 View: Human Resources Management (Employees, Safety Cert Alerts, Leave Approvals, Payroll, AI Recruiting)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Dict, List

from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.paths import get_exports_dir
from services.hr_service import HRService, PayrollRow
from ui.views.base_view import BaseModuleView
from ui.widgets.common import (
    FlowLayout,
    configure_accessible_table,
    create_step_guide,
    show_export_success_dialog,
    show_friendly_error,
)


class _EmployeeDialog(QDialog):
    """Clean dialog for adding or editing an employee and engineering cert expiry dates."""

    def __init__(self, emp: dict | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("編輯員工資料" if emp else "新增員工資料")
        self.resize(440, 500)
        emp = emp or {}

        lay = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(8)

        self.emp_id = QLineEdit(str(emp.get("emp_id", "")))
        self.emp_id.setPlaceholderText("例如：EMP-006")
        if emp.get("emp_id"):
            self.emp_id.setReadOnly(True)
        self.name = QLineEdit(str(emp.get("name", "")))
        self.department = QComboBox()
        self.department.setEditable(True)
        self.department.addItems(["機電工程部", "物業巡查部", "環保節能部", "行政與商務部", "工程部"])
        if emp.get("department"):
            self.department.setCurrentText(str(emp["department"]))

        self.position = QLineEdit(str(emp.get("position", "")))
        self.position.setPlaceholderText("例如：冷氣技師、高級機電工程師")

        self.emp_type = QComboBox()
        self.emp_type.addItems(["全職", "外僱藍卡", "合約"])
        if emp.get("employment_type"):
            self.emp_type.setCurrentText(str(emp["employment_type"]))

        self.salary = QDoubleSpinBox()
        self.salary.setRange(0, 500000)
        self.salary.setDecimals(2)
        self.salary.setValue(float(emp.get("base_salary") or 18000))

        self.currency = QComboBox()
        self.currency.addItems(["MOP", "HKD", "CNY"])
        if emp.get("currency"):
            self.currency.setCurrentText(str(emp["currency"]))

        self.hire_date = QLineEdit(str(emp.get("hire_date") or date.today().isoformat()))
        self.phone = QLineEdit(str(emp.get("phone", "")))
        self.status = QComboBox()
        self.status.addItems(["在職", "試用", "離職"])
        if emp.get("status"):
            self.status.setCurrentText(str(emp["status"]))

        self.safety_exp = QLineEdit(str(emp.get("safety_card_expiry", "")))
        self.safety_exp.setPlaceholderText("YYYY-MM-DD（選填）")
        self.blue_exp = QLineEdit(str(emp.get("blue_card_expiry", "")))
        self.blue_exp.setPlaceholderText("YYYY-MM-DD（外僱藍卡適用）")
        self.spec_name = QLineEdit(str(emp.get("special_cert_name", "")))
        self.spec_name.setPlaceholderText("例如：電工牌、高空工作證")
        self.spec_exp = QLineEdit(str(emp.get("special_cert_expiry", "")))
        self.spec_exp.setPlaceholderText("YYYY-MM-DD（選填）")
        self.notes = QLineEdit(str(emp.get("notes", "")))

        form.addRow("工號*：", self.emp_id)
        form.addRow("姓名*：", self.name)
        form.addRow("部門：", self.department)
        form.addRow("職位：", self.position)
        form.addRow("僱傭類型：", self.emp_type)
        form.addRow("基本月薪：", self.salary)
        form.addRow("幣別：", self.currency)
        form.addRow("入職日期：", self.hire_date)
        form.addRow("聯絡電話：", self.phone)
        form.addRow("在職狀態：", self.status)
        form.addRow("職安卡到期：", self.safety_exp)
        form.addRow("藍卡到期：", self.blue_exp)
        form.addRow("專業牌照：", self.spec_name)
        form.addRow("牌照到期：", self.spec_exp)
        form.addRow("備註：", self.notes)
        lay.addLayout(form)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self._validate_accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    def _validate_accept(self) -> None:
        if not self.emp_id.text().strip() or not self.name.text().strip():
            show_friendly_error(self, "欄位未填寫", "請至少填寫「工號」與「姓名」。")
            return
        self.accept()

    def get_data(self) -> dict:
        return {
            "emp_id": self.emp_id.text().strip(),
            "name": self.name.text().strip(),
            "department": self.department.currentText().strip(),
            "position": self.position.text().strip(),
            "employment_type": self.emp_type.currentText(),
            "base_salary": self.salary.value(),
            "currency": self.currency.currentText(),
            "hire_date": self.hire_date.text().strip(),
            "phone": self.phone.text().strip(),
            "status": self.status.currentText(),
            "safety_card_expiry": self.safety_exp.text().strip(),
            "blue_card_expiry": self.blue_exp.text().strip(),
            "special_cert_name": self.spec_name.text().strip(),
            "special_cert_expiry": self.spec_exp.text().strip(),
            "notes": self.notes.text().strip(),
        }


class _LeaveDialog(QDialog):
    """Dialog to submit a leave application for supervisor approval."""

    def __init__(self, employees: list[dict], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("新增員工請假申請")
        self.resize(380, 300)

        lay = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(8)

        self.emp_combo = QComboBox()
        for e in employees:
            if e.get("status") != "離職":
                self.emp_combo.addItem(f"{e['name']} ({e['emp_id']})", (e["emp_id"], e["name"]))

        self.leave_type = QComboBox()
        self.leave_type.addItems(["年假", "病假", "事假", "補假"])

        self.start_date = QDateEdit(QDate.currentDate())
        self.start_date.setCalendarPopup(True)
        self.start_date.setDisplayFormat("yyyy-MM-dd")

        self.end_date = QDateEdit(QDate.currentDate())
        self.end_date.setCalendarPopup(True)
        self.end_date.setDisplayFormat("yyyy-MM-dd")

        self.days_spin = QDoubleSpinBox()
        self.days_spin.setRange(0.5, 60.0)
        self.days_spin.setSingleStep(0.5)
        self.days_spin.setValue(1.0)

        self.reason = QLineEdit()
        self.reason.setPlaceholderText("請簡述請假事由…")

        form.addRow("申請員工：", self.emp_combo)
        form.addRow("假別：", self.leave_type)
        form.addRow("開始日期：", self.start_date)
        form.addRow("結束日期：", self.end_date)
        form.addRow("請假天數：", self.days_spin)
        form.addRow("事由備註：", self.reason)
        lay.addLayout(form)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self._validate_accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    def _validate_accept(self) -> None:
        data = self.emp_combo.currentData()
        if not data or not data[0]:
            show_friendly_error(self, "無可用在職員工", "請先新增在職員工後再提交請假申請。")
            return
        if self.end_date.date() < self.start_date.date():
            show_friendly_error(self, "日期區間錯誤", "結束日期不可早於開始日期，請重新選擇。")
            return
        self.accept()

    def get_data(self) -> dict:
        data = self.emp_combo.currentData() or ("", "")
        return {
            "emp_id": data[0],
            "emp_name": data[1],
            "leave_type": self.leave_type.currentText(),
            "start_date": self.start_date.date().toString("yyyy-MM-dd"),
            "end_date": self.end_date.date().toString("yyyy-MM-dd"),
            "days": self.days_spin.value(),
            "reason": self.reason.text().strip(),
            "status": "待審批",
        }


class HRView(BaseModuleView):
    """Clean 4-tab HR workspace tailored for Macau engineering & property companies."""

    def __init__(self, service: HRService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.service = service
        self._payroll_rows: List[PayrollRow] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(10)

        root.addWidget(
            create_step_guide(
                "人力資源管理：追蹤職安卡／外僱藍卡到期日、審批請假、程式精算月度薪資草稿，以及 AI 協助撰寫職缺與篩選履歷（所有結果均由主管審核）。"
            )
        )

        # ---- Compact KPI Strip ----
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(10)
        self._kpi_labels: Dict[str, QLabel] = {}
        for key, title in [
            ("active", "在職員工"),
            ("certs", "證照 30 日預警"),
            ("leaves", "待審請假"),
            ("candidates", "候選人履歷"),
        ]:
            tile = QFrame()
            tile.setObjectName("MetricTile")
            tl = QVBoxLayout(tile)
            tl.setContentsMargins(12, 6, 12, 6)
            tl.setSpacing(2)
            lt = QLabel(title)
            lt.setStyleSheet("color: #64748B; font-size: 9pt; font-weight: 600;")
            lv = QLabel("0")
            lv.setStyleSheet("font-size: 14pt; font-weight: 800;")
            tl.addWidget(lt)
            tl.addWidget(lv)
            self._kpi_labels[key] = lv
            kpi_row.addWidget(tile, 1)
        root.addLayout(kpi_row)

        # ---- 4 Clean Tabs ----
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_employees_tab(), "員工名冊與證照預警")
        self.tabs.addTab(self._build_leaves_tab(), "請假與審批")
        self.tabs.addTab(self._build_payroll_tab(), "月度薪資試算")
        self.tabs.addTab(self._build_recruiting_tab(), "AI 招聘與履歷篩選")
        root.addWidget(self.tabs, 1)

        self.on_refresh()

    # =========================================================================
    # Tab 1: Employees & Engineering Safety Cert Expiry Alerts
    # =========================================================================
    def _build_employees_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 8, 6, 6)
        lay.setSpacing(8)

        bar = FlowLayout(h_spacing=8, v_spacing=6)
        self.emp_search = QLineEdit()
        self.emp_search.setMinimumWidth(200)
        self.emp_search.setPlaceholderText("搜尋姓名、工號或部門…")
        self.emp_search.textChanged.connect(self._refresh_employees)
        bar.addWidget(self.emp_search)

        btn_add = QPushButton("新增員工")
        btn_add.setProperty("primary", True)
        btn_add.clicked.connect(self._on_add_employee)
        bar.addWidget(btn_add)

        btn_edit = QPushButton("編輯選取")
        btn_edit.clicked.connect(self._on_edit_employee)
        bar.addWidget(btn_edit)

        btn_more = QPushButton("⋯ 更多")
        btn_more.setProperty("ghost", True)
        menu = QMenu(self)
        menu.addAction("載入澳門工程公司範例名冊", self.on_load_sample_data)
        menu.addAction("匯入員工名冊 (CSV)…", self._on_import_employees)
        menu.addAction("匯出員工名冊 (CSV)…", self._on_export_employees)
        menu.addSeparator()
        menu.addAction("刪除選取員工", self._on_delete_employee)
        btn_more.setMenu(menu)
        bar.addWidget(btn_more)

        self.btn_toggle_alerts = QPushButton("顯示證照預警")
        self.btn_toggle_alerts.setCheckable(True)
        self.btn_toggle_alerts.setChecked(True)
        self.btn_toggle_alerts.setProperty("ghost", True)
        self.btn_toggle_alerts.toggled.connect(self._toggle_cert_drawer)
        bar.addWidget(self.btn_toggle_alerts)
        lay.addLayout(bar)

        self.emp_splitter = QSplitter(Qt.Orientation.Horizontal)

        self.emp_table = QTableWidget(0, 9)
        configure_accessible_table(self.emp_table)
        self.emp_table.setHorizontalHeaderLabels(
            ["工號", "姓名", "部門", "職位", "類型", "月薪", "職安卡到期", "藍卡到期", "狀態"]
        )
        self.emp_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.emp_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.emp_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.emp_table.horizontalHeader().setStretchLastSection(True)
        self.emp_table.doubleClicked.connect(self._on_edit_employee)
        self.emp_splitter.addWidget(self.emp_table)

        self.cert_drawer = QGroupBox("證照與藍卡到期預警（30 天內）")
        cd_lay = QVBoxLayout(self.cert_drawer)
        self.cert_table = QTableWidget(0, 4)
        configure_accessible_table(self.cert_table)
        self.cert_table.setHorizontalHeaderLabels(["員工", "證照類型", "到期日", "狀態"])
        self.cert_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.cert_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        cd_lay.addWidget(self.cert_table, 1)
        self.emp_splitter.addWidget(self.cert_drawer)

        self.emp_splitter.setSizes([760, 360])
        lay.addWidget(self.emp_splitter, 1)
        return w

    def _toggle_cert_drawer(self, show: bool) -> None:
        self.cert_drawer.setVisible(show)
        self.btn_toggle_alerts.setText("收合證照預警" if show else "顯示證照預警")

    # =========================================================================
    # Tab 2: Leave & Shift Approvals
    # =========================================================================
    def _build_leaves_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 8, 6, 6)
        lay.setSpacing(8)

        bar = FlowLayout(h_spacing=8, v_spacing=6)
        btn_new = QPushButton("新增請假申請")
        btn_new.setProperty("primary", True)
        btn_new.clicked.connect(self._on_new_leave)
        btn_approve = QPushButton("主管批准")
        btn_approve.clicked.connect(lambda: self._on_set_leave_status("已批准"))
        btn_reject = QPushButton("駁回申請")
        btn_reject.setProperty("danger", True)
        btn_reject.clicked.connect(lambda: self._on_set_leave_status("已駁回"))
        bar.addWidget(btn_new)
        bar.addWidget(btn_approve)
        bar.addWidget(btn_reject)
        lay.addLayout(bar)

        self.leave_table = QTableWidget(0, 8)
        configure_accessible_table(self.leave_table)
        self.leave_table.setHorizontalHeaderLabels(
            ["單號", "工號", "姓名", "假別", "開始日期", "結束日期", "天數", "審批狀態"]
        )
        self.leave_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.leave_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.leave_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self.leave_table, 1)
        return w

    # =========================================================================
    # Tab 3: Deterministic Monthly Payroll Draft
    # =========================================================================
    def _build_payroll_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 8, 6, 6)
        lay.setSpacing(8)

        bar = FlowLayout(h_spacing=8, v_spacing=6)
        bar.addWidget(QLabel("結算月份："))
        self.payroll_month = QLineEdit(date.today().strftime("%Y-%m"))
        self.payroll_month.setFixedWidth(105)
        bar.addWidget(self.payroll_month)

        bar.addWidget(QLabel("社保個人供款(MOP)："))
        self.fss_spin = QDoubleSpinBox()
        self.fss_spin.setRange(0, 5000)
        self.fss_spin.setValue(30.0)
        self.fss_spin.setFixedWidth(95)
        bar.addWidget(self.fss_spin)

        btn_calc = QPushButton("計算本月薪資草稿")
        btn_calc.setProperty("primary", True)
        btn_calc.clicked.connect(self._on_calc_payroll)
        bar.addWidget(btn_calc)

        self.btn_export_payroll = QPushButton("匯出 Excel + 糧單草稿")
        self.btn_export_payroll.setEnabled(False)
        self.btn_export_payroll.clicked.connect(self._on_export_payroll)
        bar.addWidget(self.btn_export_payroll)

        self.lbl_payroll_total = QLabel("合計實發：0.00")
        self.lbl_payroll_total.setStyleSheet("font-weight: 800; color: #0F766E; padding-left: 8px;")
        bar.addWidget(self.lbl_payroll_total)
        lay.addLayout(bar)

        self.payroll_table = QTableWidget(0, 9)
        configure_accessible_table(self.payroll_table)
        self.payroll_table.setHorizontalHeaderLabels(
            ["工號", "姓名", "部門", "底薪", "加班費(可填)", "津貼(可填)", "事假扣款", "社保(FSS)", "實發薪資"]
        )
        self.payroll_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self.payroll_table, 1)
        return w

    # =========================================================================
    # Tab 4: AI Recruiting (JD Generator + Batch Resume Screening)
    # =========================================================================
    def _build_recruiting_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 8, 6, 6)
        lay.setSpacing(8)

        bar = FlowLayout(h_spacing=8, v_spacing=6)
        bar.addWidget(QLabel("招聘職位："))
        self.job_title_edit = QLineEdit("機電空調維護技師")
        self.job_title_edit.setMinimumWidth(160)
        bar.addWidget(self.job_title_edit)

        bar.addWidget(QLabel("核心條件："))
        self.job_req_edit = QLineEdit("職安卡, 空調, 機電, 電工, 巡查")
        self.job_req_edit.setMinimumWidth(240)
        bar.addWidget(self.job_req_edit)

        btn_jd = QPushButton("AI 生成職缺 JD 與面試題")
        btn_jd.setProperty("primary", True)
        btn_jd.clicked.connect(self._on_generate_jd)
        bar.addWidget(btn_jd)

        btn_import_res = QPushButton("匯入履歷檔案篩選…")
        btn_import_res.clicked.connect(self._on_screen_resume_files)
        bar.addWidget(btn_import_res)
        lay.addLayout(bar)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        left = QGroupBox("職缺說明書 (JD) ／ 貼上履歷快速評分")
        l_lay = QVBoxLayout(left)
        self.jd_editor = QTextEdit()
        self.jd_editor.setPlaceholderText("按上方「AI 生成職缺 JD」，或在此直接貼上應徵者履歷並按下方按鈕評分…")
        l_lay.addWidget(self.jd_editor, 1)
        btn_screen_text = QPushButton("將上方文字作為履歷評分")
        btn_screen_text.clicked.connect(self._on_screen_pasted_resume)
        l_lay.addWidget(btn_screen_text)
        splitter.addWidget(left)

        right = QGroupBox("候選人評分排序（待主管面試確認）")
        r_lay = QVBoxLayout(right)
        self.cand_table = QTableWidget(0, 6)
        configure_accessible_table(self.cand_table)
        self.cand_table.setHorizontalHeaderLabels(["姓名", "應徵職位", "匹配分", "亮點", "待確認／風險", "狀態"])
        self.cand_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.cand_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.cand_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        r_lay.addWidget(self.cand_table, 1)
        c_btns = QHBoxLayout()
        btn_inv = QPushButton("標記：安排面試")
        btn_inv.clicked.connect(lambda: self._on_set_cand_status("建議面試"))
        btn_hire = QPushButton("標記：已錄用")
        btn_hire.clicked.connect(lambda: self._on_set_cand_status("已錄用"))
        btn_pass = QPushButton("標記：不合適")
        btn_pass.clicked.connect(lambda: self._on_set_cand_status("不合適"))
        c_btns.addWidget(btn_inv)
        c_btns.addWidget(btn_hire)
        c_btns.addWidget(btn_pass)
        r_lay.addLayout(c_btns)
        splitter.addWidget(right)

        splitter.setSizes([420, 660])
        lay.addWidget(splitter, 1)
        return w

    # =========================================================================
    # Refresh & Actions
    # =========================================================================
    def on_refresh(self) -> None:
        self._refresh_employees()
        self._refresh_leaves()
        self._refresh_candidates()
        self._refresh_kpis()

    def _refresh_kpis(self) -> None:
        emps = self.service.db.list_hr_employees()
        active_cnt = sum(1 for e in emps if e.get("status") != "離職")
        cert_cnt, leave_cnt = self.service.db.count_hr_alerts(within_days=30)
        cand_cnt = len(self.service.db.list_hr_candidates(200))

        self._kpi_labels["active"].setText(str(active_cnt))
        self._kpi_labels["certs"].setText(str(cert_cnt))
        self._kpi_labels["leaves"].setText(str(leave_cnt))
        self._kpi_labels["candidates"].setText(str(cand_cnt))
        self.emit_count_summary(f"在職員工：{active_cnt} 人｜證照預警：{cert_cnt} 項")

    def _refresh_employees(self) -> None:
        q = self.emp_search.text().strip().lower()
        emps = self.service.db.list_hr_employees()
        if q:
            emps = [
                e for e in emps
                if q in str(e.get("name", "")).lower()
                or q in str(e.get("emp_id", "")).lower()
                or q in str(e.get("department", "")).lower()
                or q in str(e.get("position", "")).lower()
            ]
        self.emp_table.setRowCount(len(emps))
        for r, e in enumerate(emps):
            vals = [
                e["emp_id"],
                e["name"],
                e.get("department", ""),
                e.get("position", ""),
                e.get("employment_type", ""),
                f"{e.get('currency', 'MOP')} {float(e.get('base_salary') or 0):,.0f}",
                e.get("safety_card_expiry", "") or "-",
                e.get("blue_card_expiry", "") or "-",
                e.get("status", "在職"),
            ]
            for c, v in enumerate(vals):
                item = QTableWidgetItem(str(v))
                if c == 0:
                    item.setData(Qt.ItemDataRole.UserRole, e)
                self.emp_table.setItem(r, c, item)

        alerts = self.service.get_cert_alerts(within_days=30)
        self.cert_table.setRowCount(len(alerts))
        for r, a in enumerate(alerts):
            status_txt = f"已過期 {-a.days_left} 天" if a.days_left < 0 else f"剩 {a.days_left} 天"
            vals = [a.emp_name, a.cert_type, a.expiry_date, status_txt]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if a.level == "已過期":
                    it.setBackground(QColor("#FEE2E2"))
                    it.setForeground(QColor("#991B1B"))
                else:
                    it.setBackground(QColor("#FEF3C7"))
                    it.setForeground(QColor("#92400E"))
                self.cert_table.setItem(r, c, it)

    def _refresh_leaves(self) -> None:
        leaves = self.service.db.list_hr_leaves(200)
        self.leave_table.setRowCount(len(leaves))
        for r, lv in enumerate(leaves):
            vals = [
                str(lv["leave_id"]),
                lv["emp_id"],
                lv["emp_name"],
                lv["leave_type"],
                lv["start_date"],
                lv["end_date"],
                str(lv["days"]),
                lv["status"],
            ]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c == 0:
                    it.setData(Qt.ItemDataRole.UserRole, int(lv["leave_id"]))
                if c == 7:
                    if v == "待審批":
                        it.setBackground(QColor("#FEF3C7"))
                        it.setForeground(QColor("#92400E"))
                    elif v == "已批准":
                        it.setBackground(QColor("#DCFCE7"))
                        it.setForeground(QColor("#166534"))
                    elif v == "已駁回":
                        it.setBackground(QColor("#FEE2E2"))
                        it.setForeground(QColor("#991B1B"))
                self.leave_table.setItem(r, c, it)

    def _refresh_candidates(self) -> None:
        cands = self.service.db.list_hr_candidates(100)
        self.cand_table.setRowCount(len(cands))
        for r, c_item in enumerate(cands):
            vals = [
                c_item["name"],
                c_item["job_title"],
                f"{float(c_item['score']):.0f}",
                c_item["highlights"],
                c_item["risks"],
                c_item["status"],
            ]
            for col, v in enumerate(vals):
                it = QTableWidgetItem(str(v))
                if col == 0:
                    it.setData(Qt.ItemDataRole.UserRole, int(c_item["cand_id"]))
                self.cand_table.setItem(r, col, it)

    def on_load_sample_data(self) -> None:
        res = self.service.load_sample_data()
        self.on_refresh()
        self.status_message.emit(
            f"已載入澳門工程公司 HR 範例：{res['employees']} 名員工、{res['leaves']} 筆請假紀錄。"
        )

    def _on_add_employee(self) -> None:
        dlg = _EmployeeDialog(parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            data = dlg.get_data()
            self.service.db.upsert_hr_employee(data)
            self.service.db.log_task(
                "人力資源管理",
                f"新增員工：{data.get('name', '')} ({data.get('emp_id', '')})",
                "完成",
                f"部門：{data.get('department', '')}｜職位：{data.get('position', '')}",
            )
            self.on_refresh()
            self.status_message.emit("已新增員工資料。")

    def _on_edit_employee(self) -> None:
        row = self.emp_table.currentRow()
        if row < 0:
            show_friendly_error(self, "未選取員工", "請先在表格中點選一位員工。")
            return
        item = self.emp_table.item(row, 0)
        if item is None:
            return
        emp = item.data(Qt.ItemDataRole.UserRole)
        dlg = _EmployeeDialog(emp=emp, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            data = dlg.get_data()
            self.service.db.upsert_hr_employee(data)
            self.service.db.log_task(
                "人力資源管理",
                f"更新員工資料：{data.get('name', '')} ({data.get('emp_id', '')})",
                "完成",
                f"狀態：{data.get('status', '')}｜部門：{data.get('department', '')}",
            )
            self.on_refresh()
            self.status_message.emit("已更新員工資料。")

    def _on_delete_employee(self) -> None:
        row = self.emp_table.currentRow()
        if row < 0:
            return
        item = self.emp_table.item(row, 0)
        if item is None:
            return
        emp = item.data(Qt.ItemDataRole.UserRole)
        if QMessageBox.question(
            self, "確認刪除", f"確定要刪除員工「{emp['name']} ({emp['emp_id']})」嗎？"
        ) == QMessageBox.StandardButton.Yes:
            self.service.db.delete_hr_employee(emp["emp_id"])
            self.service.db.log_task(
                "人力資源管理",
                f"刪除員工：{emp['name']} ({emp['emp_id']})",
                "完成",
                f"原部門：{emp.get('department', '')}",
            )
            self.on_refresh()
            self.status_message.emit(f"已刪除員工 {emp['name']}。")

    def _on_import_employees(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "匯入員工名冊 CSV", "", "CSV 檔案 (*.csv)")
        if not path:
            return
        try:
            cnt = self.service.import_employees_csv(Path(path))
        except Exception as exc:
            show_friendly_error(self, "匯入員工名冊失敗", str(exc))
            return
        self.on_refresh()
        self.status_message.emit(f"已從 CSV 匯入 {cnt} 名員工。")

    def _on_export_employees(self) -> None:
        out = get_exports_dir() / f"員工名冊_{date.today().isoformat()}.csv"
        self.service.export_employees_csv(out)
        self._last_output_path = out
        show_export_success_dialog(self, "匯出成功", f"已匯出員工名冊至：\n{out}", out)

    def _on_new_leave(self) -> None:
        emps = [e for e in self.service.db.list_hr_employees() if e.get("status") != "離職"]
        if not emps:
            show_friendly_error(self, "尚無在職員工資料", "請先在「員工名冊」新增在職員工或載入範例資料。")
            return
        dlg = _LeaveDialog(emps, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            data = dlg.get_data()
            self.service.db.add_hr_leave(data)
            self.service.db.log_task(
                "人力資源管理",
                f"提交請假申請：{data.get('emp_name', '')}（{data.get('leave_type', '')}）",
                "完成",
                f"{data.get('start_date', '')} ~ {data.get('end_date', '')}（{data.get('days', '')} 天）",
            )
            self.on_refresh()
            self.status_message.emit("已提交請假申請，等待主管審批。")

    def _on_set_leave_status(self, status: str) -> None:
        row = self.leave_table.currentRow()
        if row < 0:
            show_friendly_error(self, "未選取請假單", "請先點選一筆請假紀錄。")
            return
        item = self.leave_table.item(row, 0)
        if item is None:
            return
        leave_id = int(item.data(Qt.ItemDataRole.UserRole))
        emp_lbl = self.leave_table.item(row, 1).text() if self.leave_table.item(row, 1) else f"#{leave_id}"
        self.service.db.update_hr_leave_status(leave_id, status)
        self.service.db.log_task(
            "人力資源管理",
            f"請假審批：{emp_lbl} → {status}",
            "完成",
            f"請假單 #{leave_id} 狀態更新為 {status}",
        )
        self.on_refresh()
        self.status_message.emit(f"請假單 #{leave_id} 已標記為「{status}」。")

    def _on_calc_payroll(self) -> None:
        month_ym = self.payroll_month.text().strip() or date.today().strftime("%Y-%m")
        ot_map: Dict[str, float] = {}
        allow_map: Dict[str, float] = {}
        for r in range(self.payroll_table.rowCount()):
            eid_item = self.payroll_table.item(r, 0)
            ot_item = self.payroll_table.item(r, 4)
            al_item = self.payroll_table.item(r, 5)
            if eid_item and ot_item:
                try:
                    ot_map[eid_item.text()] = float(ot_item.text().replace(",", ""))
                except ValueError:
                    pass
            if eid_item and al_item:
                try:
                    allow_map[eid_item.text()] = float(al_item.text().replace(",", ""))
                except ValueError:
                    pass

        self._payroll_rows = self.service.calculate_payroll(
            month_ym,
            overtime_map=ot_map,
            allowance_map=allow_map,
            fss_employee_fee=self.fss_spin.value(),
        )
        self.payroll_table.setRowCount(len(self._payroll_rows))
        total_net = 0.0
        for r, row in enumerate(self._payroll_rows):
            vals = [
                row.emp_id,
                row.emp_name,
                row.department,
                f"{row.base_salary:,.2f}",
                f"{row.overtime_pay:,.2f}",
                f"{row.allowance:,.2f}",
                f"-{row.leave_deduction:,.2f}",
                f"-{row.fss_deduction:,.2f}",
                f"{row.currency} {row.net_pay:,.2f}",
            ]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c not in (4, 5):
                    it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.payroll_table.setItem(r, c, it)
            total_net += row.net_pay

        self.lbl_payroll_total.setText(f"合計實發：{total_net:,.2f}")
        self.btn_export_payroll.setEnabled(bool(self._payroll_rows))
        self.status_message.emit(f"已完成 {month_ym} 薪資確定性精算（共 {len(self._payroll_rows)} 人）。")

    def _on_export_payroll(self) -> None:
        if self.payroll_table.rowCount() > 0:
            self._on_calc_payroll()
        if not self._payroll_rows:
            return
        month_ym = self.payroll_month.text().strip() or date.today().strftime("%Y-%m")
        xlsx_p, html_p = self.service.export_payroll_report(
            month_ym, self._payroll_rows, get_exports_dir() / "hr"
        )
        self._last_output_path = xlsx_p
        show_export_success_dialog(
            self,
            "薪資草稿已匯出",
            f"已匯出 {month_ym} 月度薪資試算表與糧單草稿（待主管審核）。",
            xlsx_p,
            preview_file=html_p,
        )

    def _on_generate_jd(self) -> None:
        title = self.job_title_edit.text().strip()
        req = self.job_req_edit.text().strip()
        self.run_in_background(
            lambda progress_cb=None, cancel_check=None: self.service.generate_jd(title, "工程部", req),
            on_success=self._on_jd_ready,
            on_error=lambda err: show_friendly_error(self, "JD 生成失敗", err),
        )

    def _on_jd_ready(self, text: str) -> None:
        self.jd_editor.setPlainText(text)
        self.status_message.emit("已產出職缺說明書（JD）與面試題草稿。")

    def _on_screen_resume_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, "選取應徵者履歷檔案", "", "文件 (*.pdf *.docx *.doc *.txt *.md);;所有檔案 (*.*)"
        )
        if not files:
            return
        title = self.job_title_edit.text().strip()
        req = self.job_req_edit.text().strip()
        paths = [Path(f) for f in files]
        self.run_in_background(
            lambda progress_cb=None, cancel_check=None: self.service.screen_resume_files(title, req, paths),
            on_success=self._on_resumes_screened,
            on_error=lambda err: show_friendly_error(self, "履歷篩選失敗", err),
        )

    def _on_screen_pasted_resume(self) -> None:
        txt = self.jd_editor.toPlainText().strip()
        if not txt:
            show_friendly_error(self, "內容為空", "請先在左側文字框貼上應徵者履歷內容。")
            return
        title = self.job_title_edit.text().strip()
        req = self.job_req_edit.text().strip()
        self.run_in_background(
            lambda progress_cb=None, cancel_check=None: self.service.screen_resumes(
                title, req, [("貼上履歷", txt)]
            ),
            on_success=self._on_resumes_screened,
            on_error=lambda err: show_friendly_error(self, "履歷評分失敗", err),
        )

    def _on_resumes_screened(self, results: list) -> None:
        self.on_refresh()
        self.status_message.emit(f"已完成 {len(results)} 份履歷評分與排序。")

    def _on_set_cand_status(self, status: str) -> None:
        row = self.cand_table.currentRow()
        if row < 0:
            return
        item = self.cand_table.item(row, 0)
        if item is None:
            return
        cid = int(item.data(Qt.ItemDataRole.UserRole))
        cand_name = item.text()
        self.service.db.update_hr_candidate_status(cid, status)
        self.service.db.log_task(
            "人力資源管理",
            f"候選人審核：{cand_name} → {status}",
            "完成",
            f"履歷編號 #{cid} 狀態更新為 {status}",
        )
        self.on_refresh()
        self.status_message.emit(f"已更新候選人狀態為「{status}」。")
