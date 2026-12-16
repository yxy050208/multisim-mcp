"""Bounded discovery for a single stdio connection, within its registered tools."""
from __future__ import annotations

from collections.abc import Iterable
import re

DISCOVERY_ENV = "MULTISIM_MCP_ON_DEMAND"
PAGE_SIZE = 6
START = frozenset({"runtime_status", "discover_tools"})
_HINTS = {
    "截图": ("get_circuit_image",), "导图": ("get_circuit_image",),
    "截图导出": ("get_circuit_image",), "screenshot": ("get_circuit_image",),
    "连接": ("connect", "open_circuit", "circuit_info", "disconnect"),
    "打开": ("open_circuit",), "保存": ("save_circuit",),
    "增益": ("run_ac_single_frequency",), "gain": ("run_ac_single_frequency",),
    "工程验收": ("run_ac_single_frequency", "run_ac_sweep"),
    **{term: ("run_ac_sweep",) for term in ("良率", "蒙特卡洛", "monte carlo", "yield", "鲁棒", "robustness", "噪声", "饱和", "级联", "多级", "四阶", "六阶", "cascade", "butterworth", "bessel", "chebyshev", "二阶", "低通", "sallen", "mfb", "biquad", "反馈电容", "超前", "滞后", "compensation", "环路", "裕度", "振铃", "补偿", "容性负载", "margin", "loop", "ringing",
                                            "容差", "温漂", "工况", "tolerance", "多频", "扫频", "带宽", "截止", "相位", "反馈", "运放",
                                            "滤波", "bandwidth", "phase", "cutoff", "feedback")},
    "工程验证": ("run_transient",), "verify circuit": ("run_transient",),
    "仿真": ("run_transient", "run_spice_netlist", "run_circuit_experiment",
           "run_dc_operating_point", "run_ac_sweep", "enum_outputs"),
    "simulate": ("run_transient", "run_spice_netlist", "run_circuit_experiment"),
    **{term: ("run_transient",) for term in ("大信号", "削顶", "压摆", "阶跃", "建立时间",
                                            "slew", "clipping", "large signal")},
    "瞬态": ("run_transient", "enum_outputs"), "波形": ("run_transient", "get_output_data"),
    "选型": ("run_ac_sweep", "lookup_component_mapping"),
    **{term: ("run_spice_netlist",) for term in ("换料验证", "双运放", "多工况换料", "电源采样", "rail-sar", "采样校准", "ADC校准", "电源可靠性", "启动浪涌", "电热优化", "热降额", "降压前级", "电源架构", "闭环冷启动", "LTC3601", "LT3065", "预充限流", "浪涌优化", "高温启动", "分布式电源", "动态负载", "ADP121", "栅极驱动", "开关损耗", "电源选型", "布板复验", "C5", "C6", "C7", "C8", "C9", "C10", "C11", "硬件抖动", "过采样", "非线性校准", "ADR4533", "禁采窗口", "IBIS", "参考扰动", "单次采样校准", "铜损", "温漂补偿", "全温校准", "同步降压")},
    **{term: ("lookup_component_mapping",) for term in ("替代料", "采购", "sourcing")},
    "元件": ("schematic_component_catalog", "component_adapter_catalog", "lookup_component_mapping"),
    "原理图": ("create_schematic_from_netlist", "export_kicad_schematic"),
    "改版": ("compare_board_revisions",), "电路板": ("generate_functional_board", "compare_board_revisions"),
    "优化": ("optimize_design", "submit_design_optimization"),
    "诊断": ("diagnose_design",), "报告": ("export_formal_experiment_report", "report_bom"),
}


def enabled(value: str | None) -> bool:
    flag = (value or "").strip().lower()
    if flag not in ("", "0", "1", "false", "true"):
        raise ValueError(f"{DISCOVERY_ENV} must be 0 or 1")
    return flag in ("1", "true")


class ToolWindow:
    """Discovery changes visibility only. It never dispatches a tool."""

    def __init__(self, allowed: Iterable[str], requested: bool):
        self.allowed = frozenset(allowed)
        self.active = requested and len(self.allowed) > PAGE_SIZE
        self.visible = START if self.active else self.allowed

    def search(self, query: str, offset: int = 0) -> dict:
        if not self.active or len(query) > 100 or offset < 0:
            raise ValueError("Use a query up to 100 characters and a non-negative offset.")
        text = query.strip().casefold()
        names = self.allowed - START
        terms = re.findall(r"[a-z0-9]+", text)
        ranked = dict.fromkeys([text] if text in names else [])
        for hint, candidates in _HINTS.items():
            if hint in text:
                ranked.update(dict.fromkeys(name for name in candidates if name in names))
        if terms or text in ("", "*"):
            ranked.update(dict.fromkeys(name for name in sorted(names)
                                        if all(term in name for term in terms)))
        page = list(ranked)[offset:offset + PAGE_SIZE]
        previous = self.visible
        if page:
            self.visible = START.union(page)
        return {"tools": page, "total": len(ranked),
                "next_offset": offset + len(page) if offset + len(page) < len(ranked) else None,
                "changed": self.visible != previous}
