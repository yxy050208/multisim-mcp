"""Optional operating-point screens. No assumption of a simulator model or board approval."""
from __future__ import annotations


def _check(params, fields):
    if not isinstance(params, dict) or params.keys() != set(fields.split()):
        raise ValueError(f"请提供完整工况字段 {fields}。")
    if any(type(v) not in (int, float) or not -1e8 < v < 1e8 for v in params.values()):
        raise ValueError("工况须为有限数值。")


def check(part, op, failed, unknown):
    rating = part["ratings"]
    family = part["family"]
    if family == "ldo":
        _check(op, "vin_low_v vin_high_v load_ma tj_c max_load_loss_mw")
        lo, hi, load = op["vin_low_v"], op["vin_high_v"], op["load_ma"]
        if not (0 < lo <= hi and load > 0 and op["max_load_loss_mw"] > 0):
            raise ValueError("请核对稳压器输入、负载及耗散预算。")
        if lo < rating["vin_min_v"] or hi > rating["vin_max_v"]:
            failed.append("supply_range")
        if load > rating["iout_max_ma"]:
            failed.append("load_current")
        if not -40 <= op["tj_c"] <= 85:
            unknown.append("dropout_outside_temperature_scope")
        headroom = round(1000*(lo-rating["vout_v"]), 8)
        if headroom < rating["dropout_at_rated_ma_max_mv_to_85c"]:
            failed.append("dropout_budget")
        loss = round(max(0, hi-rating["vout_v"])*load, 8)
        if loss > op["max_load_loss_mw"]:
            failed.append("load_loss")
        return dict(headroom_mv=headroom, nominal_load_loss_mw=loss)

    if family == "nmos":
        _check(op, "vds_peak_v vgs_on_v id_ma tsp_c tj_c")
        if min(op["vds_peak_v"], op["vgs_on_v"], op["id_ma"]) <= 0:
            raise ValueError("仅支持正向 N 沟道开关工况。")
        margin = rating["vds_abs_max_v"] - op["vds_peak_v"]
        if margin <= 0:
            failed.append("no_vds_margin")
        if not 25 <= op["tj_c"] <= 150:
            unknown.append("vds_outside_temperature_scope")
        if op["vgs_on_v"] > rating["vgs_abs_max_v"]:
            failed.append("gate_voltage")
        if op["vgs_on_v"] != 10 or op["tsp_c"] != 25:
            unknown.append("unqualified_gate_or_solder_temperature")
        elif op["id_ma"] > rating["id_max_10v_tsp25_ma"]:
            failed.append("drain_current")
        return dict(vds_margin_v=margin, conduction_loss_verified=False)

    if family == "adc":
        _check(op, "vdd_v fsr_v signal_min_v signal_max_v channels sps_per_channel")
        fsr, channels = op["fsr_v"], op["channels"]
        if (fsr not in (.256, .512, 1.024, 2.048, 4.096, 6.144) or type(channels) is not int
                or channels <= 0 or op["sps_per_channel"] <= 0 or op["signal_min_v"] > op["signal_max_v"]):
            raise ValueError("请核对 ADC 正满量程、单端输入、通道数和采样率。")
        if not rating["vdd_min_v"] <= op["vdd_v"] <= rating["vdd_max_v"]:
            failed.append("supply_range")
        if channels > rating["single_ended_channels"]:
            failed.append("input_channels")
        if op["signal_min_v"] < 0 or op["signal_max_v"] > op["vdd_v"] or op["signal_max_v"] >= fsr:
            failed.append("input_range")
        rate = channels*op["sps_per_channel"]
        if rate > rating["max_sps"]:
            failed.append("aggregate_sample_rate")
        return dict(required_sps=rate, lsb_uv=1e6*fsr/2**(rating["bits"]-1),
                    simultaneous=False, bus_timing_verified=False)

    unknown.append("unsupported_operating_point")
    return {}
