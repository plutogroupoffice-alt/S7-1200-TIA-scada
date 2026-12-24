"""
Physics-Accurate Kinco K606-24DR PLC Simulator & Embedded Modbus TCP Loopback Server.
All simulated frames carry data_source='SIMULATION' and is_simulated=True so simulation data
is strictly segregated from real production records.
"""

from __future__ import annotations

import asyncio
import random
import time
from typing import Any

from pymodbus.server import ModbusTcpServer
from pymodbus.simulator import DataType, SimData, SimDevice

from pluto_scada.plc.tag_catalog import (
    SETPOINT_LIMITS,
    WRITABLE_MOMENTARY_COILS,
    WRITABLE_SETPOINT_REGISTERS,
    WRITABLE_TOGGLE_COILS,
    decode_dint32,
    encode_dint32,
    format_scaled_value,
    load_verified_tag_specs,
    s16_to_u16,
    u16_to_s16,
)


class KincoPLCSimulator:
    """
    Faithful simulation of the 381-network MAIN_MAIN.ilp program on Kinco K606-24DR:
    - Parallel AUTO_STEP (Weighing) + MIX_STEP (Mixing, Timed Oil Injection & Pneumatic Discharge)
    - 32-bit DINT 0.01 kg scale dynamics with inflight material & optional manual addition
    - Manual Touch ON / Touch OFF for all 7 actuators + sequence permissives
    - Hardware fault injection (E-STOP, Overloads, Scale Timeout) for training & commissioning tests
    """

    def __init__(self, speed_multiplier: float = 1.0) -> None:
        self.speed_multiplier = max(0.5, min(25.0, float(speed_multiplier)))
        self._specs = {sp.symbol: sp for sp in load_verified_tag_specs()}
        self.raw: dict[str, Any] = {}
        self._step_timer: float = 0.0
        self._mix_accum: float = 0.0
        # 2.11.6 — كسور ثانية لعدّ الاستكمال (القيمة المحفوظة تُضاف إليها، لا تُستبدل)
        self._resume_mix_frac: float = 0.0
        self._resume_disch_frac: float = 0.0
        self._oil_accum: float = 0.0
        self._disch_accum: float = 0.0
        # ذكرى إنذار توقف تغذية الخام (%M27.1) ونبضة %SM0.3 — لأجل السرينة الثانية فقط
        self._feed_tmo_mem: bool = False
        self._sm03_accum: float = 0.0
        self._last_tick = time.monotonic()
        self.reset_to_defaults()

    def reset_to_defaults(self) -> None:
        for sym, sp in self._specs.items():
            self.raw[sym] = False if sp.data_type == "BOOL" else 0

        # Healthy Limit Switches (Closed = True, Open = False)
        self.raw["S_GATE_CLS"] = True
        self.raw["S_GATE_OPN"] = False
        self.raw["S_MXG_CLS"] = True
        self.raw["S_MXG_OPN"] = False
        self.raw["OK_GATE_CLS"] = True

        # Default Retentive Setpoints (raw PLC units: DINT weights = kg * 100)
        self.raw["WEIGHT_SP"] = 50000       # 500.00 kg
        self.raw["MIN_WT_SP"] = 1000        # 10.00 kg
        self.raw["MAX_CAP_SP"] = 150000     # 1500.00 kg
        self.raw["EMPTY_WT_SP"] = 250       # 2.50 kg
        self.raw["TOL_WT_SP"] = 150         # 1.50 kg
        self.raw["MAX_OVER_SP"] = 1000      # 10.00 kg
        self.raw["INFLIGHT_WT"] = 185       # 1.85 kg
        self.raw["DEF_INFL_SP"] = 185
        self.raw["MIN_INFL_SP"] = 10
        self.raw["MAX_INFL_SP"] = 1500
        self.raw["INFL_DIV_SP"] = 2
        self.raw["MIN_CORR_SP"] = 5
        self.raw["STAB_BAND_SP"] = 15
        self.raw["MIN_GAIN_SP"] = 50
        self.raw["NET_COMP_WT"] = 0

        self.raw["MAX_JOG_SP"] = 4
        self.raw["MIX_TIME_SP"] = 30        # 30 s default in sim (configurable up to 3600s)
        self.raw["DISCH_TM_SP"] = 10        # 10 s discharge
        self.raw["SETTLE_T_SP"] = 15        # 1.5 s
        self.raw["MAX_STL_T_SP"] = 40       # 4.0 s
        self.raw["JOG_ON_T_SP"] = 35
        self.raw["STAB_CHK_T_SP"] = 25
        self.raw["MIX_RDY_T_SP"] = 15
        self.raw["GATE_CLS_T_SP"] = 10
        self.raw["GATE_CLR_T_SP"] = 10
        self.raw["SAQ_DLY_SP"] = 10
        self.raw["PURGE_T_SP"] = 20         # 2.0 s
        self.raw["SC_CLR_T_SP"] = 20        # 2.0 s
        self.raw["FEED_TMO_SP"] = 60
        self.raw["DUMP_TMO_SP"] = 30
        self.raw["MB_TMO_T_SP"] = 30
        self.raw["REQ_BATCH_SP"] = 5
        self.raw["SCALE_MUL_SP"] = 1
        self.raw["OIL_DLY_SP"] = 6          # 6 s delay in sim (20s in field)
        self.raw["OIL_DUR_SP"] = 8          # 8 s duration in sim (15s in field)

        # Default Mode Switches
        self.raw["AUTO_MODE"] = True
        self.raw["CFG_NET_COMP"] = True
        self.raw["CFG_SGL_BCH"] = True
        self.raw["CFG_OIL_EN"] = True
        self.raw["WT_IS_STABLE"] = True
        self.raw["BCH_ZERO_OK"] = True
        self.raw["MIX_IS_EMPTY"] = True
        self._recompute_permissives()

    def _recompute_permissives(self) -> None:
        r = self.raw
        r["FLT_ESTOP"] = bool(r["I_ESTOP"])
        r["FLT_OV_MIX"] = bool(r["OV_MIXER"])
        r["FLT_OV_SQMZ"] = bool(r["OV_SAQ_MEZ"])
        r["FLT_OV_SQFN"] = bool(r["OV_SAQ_FIN"])
        r["FLT_OV_SCMX"] = bool(r["OV_SC_MIX"])
        r["FLT_OV_OIL"] = bool(r["OV_OIL_PMP"])

        r["ALM_L_MIX"] = r["FLT_OV_MIX"]
        r["ALM_L_SQMZ"] = r["FLT_OV_SQMZ"]
        r["ALM_L_SQFN"] = r["FLT_OV_SQFN"]
        r["ALM_L_SCMX"] = r["FLT_OV_SCMX"]
        r["ALM_L_OIL"] = r["FLT_OV_OIL"]

        r["ANY_OV_FLT"] = any([
            r["FLT_ESTOP"], r["FLT_OV_MIX"], r["FLT_OV_SQMZ"], r["FLT_OV_SQFN"], r["FLT_OV_SCMX"]
        ])
        r["ANY_ALARM"] = any([
            r["ANY_OV_FLT"], r["FLT_OV_OIL"], r["ALM_MB_SCALE"], r["ALM_OVER_WT"],
            r["ALM_UNDER_WT"], r["ALM_MAX_CAP"], r["ALM_FEED_TMO"], r["ALM_DUMP_TMO"], r["ALM_BAD_SP"],
        ])

        no_estop = not r["FLT_ESTOP"]
        seq = bool(r["CFG_MAN_SEQ"])
        r["MAN_OK_MIX"] = no_estop and not r["FLT_OV_MIX"]
        r["MAN_OK_SQFN"] = no_estop and not r["FLT_OV_SQFN"]
        r["MAN_OK_SCMX"] = no_estop and not r["FLT_OV_SCMX"] and (not seq or r["Q_SAQ_FIN"])
        r["MAN_OK_MXG"] = no_estop and (not seq or (r["Q_SAQ_FIN"] and r["Q_SC_MIX"] and not r["Q_GATE_MEZ"]))
        r["MAN_OK_GATE"] = no_estop and (not seq or (r["Q_MIXER"] and not r["Q_GATE_MIX"]))
        r["MAN_OK_SQMZ"] = no_estop and not r["FLT_OV_SQMZ"] and (not seq or not r["Q_GATE_MEZ"])
        r["MAN_OK_OIL"] = no_estop and not r["FLT_OV_OIL"] and (not seq or (r["Q_MIXER"] and not r["Q_GATE_MIX"]))

        # Effective setpoint & cutoff
        comp = r["NET_COMP_WT"] if r["CFG_NET_COMP"] else 0
        eff = max(r["MIN_WT_SP"], r["WEIGHT_SP"] - comp)
        r["EFF_SP_WT"] = eff
        r["CUTOFF_WT"] = max(0, eff - r["INFLIGHT_WT"])
        if r["CFG_SGL_BCH"]:
            r["REM_BCH_CNT"] = max(0, int(r["REQ_BATCH_SP"]) - int(r["DONE_BCH_CNT"]))
        else:
            r["REM_BCH_CNT"] = 0

    def step(self, dt_real: float | None = None) -> None:
        now = time.monotonic()
        dt = (dt_real if dt_real is not None else (now - self._last_tick)) * self.speed_multiplier
        self._last_tick = now
        dt = max(0.01, min(2.0, dt))
        r = self.raw
        self._sm03_accum += dt

        self._recompute_permissives()

        # Emergency or Critical Motor Fault stops SYS_RUN
        if r["ANY_OV_FLT"] and r["SYS_RUN"]:
            r["SYS_RUN"] = False
            for k in ("AU_MIXER", "AU_SAQ_MEZ", "AU_SAQ_FIN", "AU_SC_MIX", "AU_GATE_MEZ", "AU_GATE_MIX", "AU_OIL_PMP"):
                r[k] = False

        if r["AUTO_MODE"] and r["SYS_RUN"]:
            self._step_auto_weigh(dt)
            self._step_auto_mix(dt)
        elif not r["AUTO_MODE"]:
            r["SYS_RUN"] = False
            # 2.11.6 — الشبكات 384–389: استكمال العدّ من نقطة التوقف في الوضع اليدوي
            self._resume_continuation(dt)

        # Drive Physical Outputs %Q0.0 .. %Q0.7 (Networks 248..254)
        if r["AUTO_MODE"]:
            r["Q_MIXER"] = bool(r["SYS_RUN"] and r["AU_MIXER"] and not r["FLT_ESTOP"] and not r["FLT_OV_MIX"])
            r["Q_SAQ_MEZ"] = bool(r["SYS_RUN"] and r["AU_SAQ_MEZ"] and not r["FLT_ESTOP"] and not r["FLT_OV_SQMZ"])
            r["Q_SAQ_FIN"] = bool(r["SYS_RUN"] and r["AU_SAQ_FIN"] and not r["FLT_ESTOP"] and not r["FLT_OV_SQFN"])
            r["Q_SC_MIX"] = bool(r["SYS_RUN"] and r["AU_SC_MIX"] and not r["FLT_ESTOP"] and not r["FLT_OV_SCMX"])
            r["Q_GATE_MEZ"] = bool(r["SYS_RUN"] and r["AU_GATE_MEZ"] and not r["Q_GATE_MIX"])
            r["Q_GATE_MIX"] = bool(r["SYS_RUN"] and r["AU_GATE_MIX"] and not r["Q_GATE_MEZ"])
            r["Q_OIL_PMP"] = bool(r["SYS_RUN"] and r["AU_OIL_PMP"] and r["Q_MIXER"] and not r["FLT_OV_OIL"])
        else:
            r["Q_MIXER"] = bool(r["AUX_MAN_MIX"] and r["MAN_OK_MIX"])
            r["Q_SAQ_MEZ"] = bool(r["AUX_MAN_SQMZ"] and r["MAN_OK_SQMZ"])
            r["Q_SAQ_FIN"] = bool(r["AUX_MAN_SQFN"] and r["MAN_OK_SQFN"])
            r["Q_SC_MIX"] = bool(r["AUX_MAN_SCMX"] and r["MAN_OK_SCMX"])
            r["Q_GATE_MEZ"] = bool(r["AUX_MAN_GATE"] and r["MAN_OK_GATE"])
            r["Q_GATE_MIX"] = bool(r["AUX_MAN_MXG"] and r["MAN_OK_MXG"])
            r["Q_OIL_PMP"] = bool(r["AUX_MAN_OIL"] and r["MAN_OK_OIL"])

            # Manual scale physics
            if r["Q_SAQ_MEZ"]:
                r["ACT_WEIGHT"] = min(r["MAX_CAP_SP"], int(r["ACT_WEIGHT"] + 4500 * dt))
                r["WT_IS_STABLE"] = False
            elif r["Q_GATE_MEZ"]:
                r["ACT_WEIGHT"] = max(0, int(r["ACT_WEIGHT"] - 9500 * dt))
                r["WT_IS_STABLE"] = r["ACT_WEIGHT"] == 0
            else:
                r["WT_IS_STABLE"] = True

        # Update Gate Limit Switches
        r["S_GATE_OPN"] = bool(r["Q_GATE_MEZ"])
        r["S_GATE_CLS"] = not bool(r["Q_GATE_MEZ"])
        r["OK_GATE_CLS"] = bool(r["S_GATE_CLS"])
        r["S_MXG_OPN"] = bool(r["Q_GATE_MIX"])
        r["S_MXG_CLS"] = not bool(r["Q_GATE_MIX"])
        r["MIX_IS_EMPTY"] = bool(not r["MIX_HAS_BCH"] and r["S_MXG_CLS"] and int(r["MIX_STEP"]) == 0)
        r["Q_ALARM"] = bool(r["ANY_ALARM"] and not r["MUTE_BTN"])
        # السرينة الثانية (%Q1.0) — نفس معادلة شبكة PLC 331:
        #   Q_SIREN_2 = WAIT_ADD_LMP OR (%M27.1 AND %SM0.3)
        # %M27.1 هو ذكرى إنذار توقف تغذية الخام (ALM_FEED_TMO) بنبضة %SM0.3، وهي
        # تخضع لكتم الأعطال — بخلاف انتظار الإضافة اليدوية الذي يعمل حتى انتهاء الانتظار.
        self._feed_tmo_mem = bool(r["ANY_ALARM"]) and bool(self._feed_tmo_mem or r["ALM_FEED_TMO"])
        sm03 = (self._sm03_accum % 1.0) < 0.5     # نبضة 0.5 ث على / 0.5 ث إيقاف
        r["Q_SIREN_2"] = bool(r["WAIT_ADD_LMP"] or (self._feed_tmo_mem and sm03))
        r["RAW_MB_W0"] = r["ACT_WEIGHT"] & 0xFFFF
        r["RAW_MB_W1"] = (r["ACT_WEIGHT"] >> 16) & 0xFFFF
        self._recompute_permissives()

    def _step_auto_weigh(self, dt: float) -> None:
        r = self.raw
        st = int(r["AUTO_STEP"])
        self._step_timer += dt

        if st == 0:
            if r["CFG_SGL_BCH"] and int(r["DONE_BCH_CNT"]) >= int(r["REQ_BATCH_SP"]):
                r["BCH_TGT_DONE"] = True
                r["SYS_RUN"] = False
                return
            r["AUTO_STEP"] = 2
            self._step_timer = 0.0

        elif st == 2:
            r["AU_SAQ_FIN"] = True
            if self._step_timer >= 0.5:
                r["OK_SAQ_FIN"] = True
                r["AUTO_STEP"] = 4
                self._step_timer = 0.0

        elif st == 4:
            r["AU_SC_MIX"] = True
            if self._step_timer >= 0.5:
                r["OK_SC_RUN"] = True
                r["AUTO_STEP"] = 6
                self._step_timer = 0.0

        elif st == 6:
            r["AU_MIXER"] = True
            if self._step_timer >= 0.6:
                r["OK_MIXER"] = True
                r["LINE_RDY_RUN"] = True
                r["AUTO_STEP"] = 8
                self._step_timer = 0.0

        elif st == 8:
            if r["DUMP_IN_PROG"]:
                r["AUTO_STEP"] = 40
            elif r["CFG_SGL_BCH"] and int(r["WEIGH_BCH_CNT"]) >= int(r["REQ_BATCH_SP"]):
                r["AUTO_STEP"] = 90
            else:
                r["AUTO_STEP"] = 9
            self._step_timer = 0.0

        elif st == 9:
            # Auto-zero scale before weighing
            r["AU_SAQ_MEZ"] = False
            r["AU_GATE_MEZ"] = False
            if self._step_timer >= 0.4:
                r["ACT_WEIGHT"] = 0
                r["BCH_ZERO_OK"] = True
                r["JOG_CNT_ACT"] = 0
                r["AUTO_STEP"] = 10
                self._step_timer = 0.0

        elif st == 10:
            # Coarse Feed (PLC 1ms scan cuts off immediately upon reaching CUTOFF_WT)
            r["AU_SAQ_MEZ"] = True
            r["WT_IS_STABLE"] = False
            feed_rate = max(3500.0, r["EFF_SP_WT"] * 0.28)  # ~3.5 sec coarse feed
            next_wt = int(r["ACT_WEIGHT"] + feed_rate * dt)
            if next_wt >= r["CUTOFF_WT"]:
                r["ACT_WEIGHT"] = int(r["CUTOFF_WT"] + random.randint(0, 12))
                r["AU_SAQ_MEZ"] = False
                r["STOP_SNAP_WT"] = r["ACT_WEIGHT"]
                r["AUTO_STEP"] = 20
                self._step_timer = 0.0
            else:
                r["ACT_WEIGHT"] = next_wt

        elif st == 20:
            # In-flight material lands once and scale settles
            if r["ACT_WEIGHT"] <= r["STOP_SNAP_WT"]:
                infl_actual = r["INFLIGHT_WT"] + random.randint(-12, 14)
                r["ACT_WEIGHT"] = r["STOP_SNAP_WT"] + max(0, infl_actual)
            if self._step_timer >= 0.8:
                r["WT_IS_STABLE"] = True
                r["SETTLED_1_WT"] = r["ACT_WEIGHT"]
                r["MEAS_INFL_WT"] = max(0, r["SETTLED_1_WT"] - r["STOP_SNAP_WT"])
                r["FINAL_BCH_WT"] = r["ACT_WEIGHT"]
                r["LAST_WT_ERR"] = r["ACT_WEIGHT"] - r["EFF_SP_WT"]
                if r["LAST_WT_ERR"] < -r["TOL_WT_SP"] and r["JOG_CNT_ACT"] < r["MAX_JOG_SP"]:
                    r["AUTO_STEP"] = 25
                else:
                    r["NET_COMP_WT"] = max(0, r["LAST_WT_ERR"]) if r["CFG_NET_COMP"] else 0
                    r["AUTO_STEP"] = 28
                self._step_timer = 0.0

        elif st == 25:
            # Fine Jog pulse
            r["AU_SAQ_MEZ"] = True
            r["WT_IS_STABLE"] = False
            deficit = max(20, r["EFF_SP_WT"] - r["ACT_WEIGHT"])
            r["ACT_WEIGHT"] += int(min(deficit + random.randint(-8, 8), deficit * 0.85 + 25))
            r["AU_SAQ_MEZ"] = False
            r["JOG_CNT_ACT"] = int(r["JOG_CNT_ACT"]) + 1
            r["AUTO_STEP"] = 26
            self._step_timer = 0.0

        elif st == 26:
            if self._step_timer >= 0.5:
                r["WT_IS_STABLE"] = True
                r["FINAL_BCH_WT"] = r["ACT_WEIGHT"]
                r["LAST_WT_ERR"] = r["ACT_WEIGHT"] - r["EFF_SP_WT"]
                if r["LAST_WT_ERR"] < -r["TOL_WT_SP"] and r["JOG_CNT_ACT"] < r["MAX_JOG_SP"]:
                    r["AUTO_STEP"] = 25
                else:
                    r["NET_COMP_WT"] = max(0, r["LAST_WT_ERR"]) if r["CFG_NET_COMP"] else 0
                    r["AUTO_STEP"] = 28
                self._step_timer = 0.0

        elif st == 28:
            # Check if Manual Addition is enabled (%M71.x or direct step 35)
            r["POST_ADD_WT"] = r["FINAL_BCH_WT"]
            r["MANUAL_ADD_W"] = 0
            r["AUTO_STEP"] = 35
            self._step_timer = 0.0

        elif st == 30:
            r["WAIT_ADD_LMP"] = True

        elif st == 35:
            # Wait for Mixer to be empty (Parallel sync stage!)
            r["WAIT_ADD_LMP"] = False
            if int(r["MIX_STEP"]) == 0 and not r["MIX_HAS_BCH"] and r["S_MXG_CLS"] and r["Q_MIXER"]:
                r["WAIT_MIX_EMP"] = False
                r["DUMP_IN_PROG"] = True
                r["AUTO_STEP"] = 40
                self._step_timer = 0.0
            else:
                r["WAIT_MIX_EMP"] = True

        elif st == 40:
            # Open Scale Gate to dump batch into Mixer
            r["AU_GATE_MEZ"] = True
            r["WT_IS_STABLE"] = False
            dump_rate = max(12000.0, r["POST_ADD_WT"] * 0.75)
            r["ACT_WEIGHT"] = max(0, int(r["ACT_WEIGHT"] - dump_rate * dt))
            if r["ACT_WEIGHT"] <= r["EMPTY_WT_SP"] and self._step_timer >= 1.2:
                r["ACT_WEIGHT"] = 0
                r["WT_IS_STABLE"] = True
                r["AU_GATE_MEZ"] = False
                r["AUTO_STEP"] = 45
                self._step_timer = 0.0

        elif st == 45:
            # Gate closed -> Hand off batch to Mixer (MIX_STEP = 50) & loop back to weigh next batch!
            r["AU_GATE_MEZ"] = False
            if self._step_timer >= 0.4 and int(r["MIX_STEP"]) == 0:
                if r["CFG_SGL_BCH"]:
                    r["WEIGH_BCH_CNT"] = int(r["WEIGH_BCH_CNT"]) + 1
                r["MIX_ELAP_S"] = 0
                r["MIX_REM_S"] = int(r["MIX_TIME_SP"])
                r["DISCH_ELAP_S"] = 0
                r["DISCH_REM_S"] = int(r["DISCH_TM_SP"])
                r["OIL_ELAP_S"] = 0
                r["OIL_REM_S"] = int(r["OIL_DUR_SP"]) if r["CFG_OIL_EN"] else 0
                r["OIL_DONE_BCH"] = False
                r["MIX_HAS_BCH"] = True
                r["DUMP_IN_PROG"] = False
                r["MIX_STEP"] = 50
                self._mix_accum = 0.0
                self._oil_accum = 0.0
                self._disch_accum = 0.0
                if r["CFG_SGL_BCH"] and int(r["WEIGH_BCH_CNT"]) >= int(r["REQ_BATCH_SP"]):
                    r["AUTO_STEP"] = 90
                else:
                    r["AUTO_STEP"] = 9
                self._step_timer = 0.0

    def _resume_continuation(self, dt: float) -> bool:
        """2.11.6 — استكمال عدّ الزمن من نقطة التوقف (الشبكات 384–389 في البرنامج).

        نفس شرط البرنامج حرفياً: العلم مرفوع، الوضع يدوي، لا طوارئ ولا أوفرلود،
        والعدّ يتبع **المخارج الفعلية** لا الخطوة المحفوظة (الخطوة تُصفَّر بالإيقاف):
          • خلاط دار وبوابة مغلقة ⇒ زمن الخلط يتقدّم (حتى زمن الخلط المطلوب فقط)
          • بوابة تفريغ مفتوحة فوق بريمة وساقية دارتين ⇒ زمن التفريغ يتقدّم

        قبل 2.11.6 لم يكن لهذا مسار أبداً: العدّ كان محصوراً في الحالة الأوتوماتيكية,
        فكان الزمن يتجمّد على قيمته القديمة بعد أي إيقاف — وهو عطل المشغّل نفسه.
        """
        r = self.raw
        if not r.get("RESUME_CONT") or r.get("AUTO_MODE"):
            return False
        if r.get("FLT_ESTOP"):
            return False

        # إعلان الاكتمال (الشبكات 386–389) — يظهر للمشغّل على الشاشة
        mix_done = int(r["MIX_ELAP_S"]) >= int(r["MIX_TIME_SP"])
        disch_done = int(r["DISCH_ELAP_S"]) >= int(r["DISCH_TM_SP"])
        r["RESUME_MIX_DONE"] = bool(mix_done)
        r["RESUME_DISCH_DONE"] = bool(disch_done)

        # العدّ **يُضاف** إلى القيمة المحفوظة كما في «ADD 1, MIX_ELAP_S» بالبرنامج.
        # لا نبني من صفر: القيمة المجمّدة هي نقطة التوقف التي يطلب المشغّل متابعتها.
        if r.get("Q_MIXER") and not r.get("Q_GATE_MIX") and not r.get("FLT_OV_MIX") \
                and int(r["MIX_ELAP_S"]) < int(r["MIX_TIME_SP"]):
            self._resume_mix_frac += dt
            whole = int(self._resume_mix_frac)
            if whole >= 1:
                self._resume_mix_frac -= whole
                r["MIX_ELAP_S"] = min(int(r["MIX_ELAP_S"]) + whole, int(r["MIX_TIME_SP"]))
                r["MIX_REM_S"] = max(0, int(r["MIX_TIME_SP"]) - int(r["MIX_ELAP_S"]))

        if r.get("Q_GATE_MIX") and r.get("Q_SC_MIX") and r.get("Q_SAQ_FIN") \
                and not r.get("FLT_OV_SCMX") and not r.get("FLT_OV_SQFN") \
                and int(r["DISCH_ELAP_S"]) < int(r["DISCH_TM_SP"]):
            self._resume_disch_frac += dt
            whole_d = int(self._resume_disch_frac)
            if whole_d >= 1:
                self._resume_disch_frac -= whole_d
                r["DISCH_ELAP_S"] = min(int(r["DISCH_ELAP_S"]) + whole_d, int(r["DISCH_TM_SP"]))
                r["DISCH_REM_S"] = max(0, int(r["DISCH_TM_SP"]) - int(r["DISCH_ELAP_S"]))
        return True

    def _step_auto_mix(self, dt: float) -> None:
        r = self.raw
        mst = int(r["MIX_STEP"])
        if mst == 0:
            r["AU_GATE_MIX"] = False
            r["AU_OIL_PMP"] = False
            r["OIL_WAIT_DLY"] = False
            r["OIL_ACT_RUN"] = False
            return

        if mst == 50:
            r["AU_GATE_MIX"] = False
            oil_en = bool(r["CFG_OIL_EN"])
            # Advance mix timer unless oil pump faulted before completing dose
            if not (oil_en and not r["OIL_DONE_BCH"] and r["FLT_OV_OIL"]):
                self._mix_accum += dt
                r["MIX_ELAP_S"] = int(self._mix_accum)
                r["MIX_REM_S"] = max(0, int(r["MIX_TIME_SP"]) - int(r["MIX_ELAP_S"]))

            if oil_en and not r["OIL_DONE_BCH"]:
                if int(r["MIX_ELAP_S"]) < int(r["OIL_DLY_SP"]):
                    r["OIL_WAIT_DLY"] = True
                    r["AU_OIL_PMP"] = False
                    r["OIL_ACT_RUN"] = False
                    r["OIL_REM_S"] = int(r["OIL_DUR_SP"])
                else:
                    r["OIL_WAIT_DLY"] = False
                    if not r["FLT_OV_OIL"]:
                        r["AU_OIL_PMP"] = True
                        r["OIL_ACT_RUN"] = True
                        self._oil_accum += dt
                        r["OIL_ELAP_S"] = min(int(r["OIL_DUR_SP"]), int(self._oil_accum))
                        r["OIL_REM_S"] = max(0, int(r["OIL_DUR_SP"]) - int(r["OIL_ELAP_S"]))
                        if int(r["OIL_ELAP_S"]) >= int(r["OIL_DUR_SP"]):
                            r["OIL_DONE_BCH"] = True
                            r["AU_OIL_PMP"] = False
                            r["OIL_ACT_RUN"] = False
                            r["OIL_REM_S"] = 0
                    else:
                        r["AU_OIL_PMP"] = False
                        r["OIL_ACT_RUN"] = False
            else:
                r["OIL_WAIT_DLY"] = False
                r["AU_OIL_PMP"] = False
                r["OIL_ACT_RUN"] = False

            if int(r["MIX_ELAP_S"]) >= int(r["MIX_TIME_SP"]) and (not oil_en or r["OIL_DONE_BCH"]):
                r["MIX_REM_S"] = 0
                r["DISCH_ELAP_S"] = 0
                r["DISCH_REM_S"] = int(r["DISCH_TM_SP"])
                self._disch_accum = 0.0
                r["MIX_STEP"] = 70

        elif mst == 70:
            # Open Pneumatic Mixer Gate to discharge mixed batch into Screw & Final Elevator
            if not r["FLT_OV_SQFN"] and not r["FLT_OV_SCMX"] and not r["Q_GATE_MEZ"]:
                r["AU_GATE_MIX"] = True
                self._disch_accum += dt
                r["DISCH_ELAP_S"] = int(self._disch_accum)
                r["DISCH_REM_S"] = max(0, int(r["DISCH_TM_SP"]) - int(r["DISCH_ELAP_S"]))
                if int(r["DISCH_ELAP_S"]) >= int(r["DISCH_TM_SP"]):
                    r["AU_GATE_MIX"] = False
                    r["DISCH_REM_S"] = 0
                    r["MIX_HAS_BCH"] = False
                    r["OIL_DONE_BCH"] = False
                    r["OIL_ELAP_S"] = 0
                    r["OIL_REM_S"] = 0
                    r["MIX_STEP"] = 75
                    self._disch_accum = 0.0
            else:
                r["AU_GATE_MIX"] = False

        elif mst == 75:
            r["AU_GATE_MIX"] = False
            if not r["CFG_SGL_BCH"]:
                r["BATCH_COUNT"] = int(r["BATCH_COUNT"]) + 1
                r["MIX_STEP"] = 0
            else:
                rem = int(r["REQ_BATCH_SP"]) - int(r["DONE_BCH_CNT"])
                if rem > 1:
                    r["BATCH_COUNT"] = int(r["BATCH_COUNT"]) + 1
                    r["DONE_BCH_CNT"] = int(r["DONE_BCH_CNT"]) + 1
                    r["MIX_STEP"] = 0
                else:
                    r["MIX_STEP"] = 78
                    self._disch_accum = 0.0

        elif mst == 78:
            # Screw clear timer
            self._disch_accum += dt
            if self._disch_accum >= 0.8:
                r["AU_SC_MIX"] = False
                r["AU_MIXER"] = False
                r["MIX_STEP"] = 80
                self._disch_accum = 0.0

        elif mst == 80:
            # Final elevator purge -> Order completed!
            self._disch_accum += dt
            if self._disch_accum >= 0.8:
                r["BATCH_COUNT"] = int(r["BATCH_COUNT"]) + 1
                r["DONE_BCH_CNT"] = int(r["DONE_BCH_CNT"]) + 1
                r["BCH_TGT_DONE"] = True
                r["AU_SAQ_FIN"] = False
                r["LINE_RDY_RUN"] = False
                r["SYS_RUN"] = False
                r["MIX_STEP"] = 0
                r["AUTO_STEP"] = 0

    def apply_write(self, symbol: str, value: Any) -> dict[str, Any]:
        sp = self._specs.get(symbol)
        if sp is None:
            raise ValueError(f"Unknown tag: {symbol}")
        if sp.access_mode != "RW":
            raise PermissionError(f"Tag {symbol} is Read-Only")

        if symbol in SETPOINT_LIMITS:
            lo, hi = SETPOINT_LIMITS[symbol]
            fval = float(value)
            if fval < lo or fval > hi:
                raise ValueError(f"Setpoint {symbol}={fval} out of bounds [{lo}..{hi}]")

        r = self.raw
        if symbol in WRITABLE_MOMENTARY_COILS:
            if symbol == "START_BTN":
                if not r["FLT_ESTOP"] and r["AUTO_MODE"]:
                    if r["CFG_SGL_BCH"] and int(r["DONE_BCH_CNT"]) >= int(r["REQ_BATCH_SP"]):
                        r["DONE_BCH_CNT"] = 0
                        r["WEIGH_BCH_CNT"] = 0
                    r["BCH_TGT_DONE"] = False
                    r["SYS_RUN"] = True
            elif symbol == "STOP_BTN":
                r["SYS_RUN"] = False
                # 2.11.6 — شبكة 64: الإيقاف الفوري ينهي الاستكمال (لا عدّ بلا إشراف)
                r["RESUME_CONT"] = False
                for k in ("AU_MIXER", "AU_SAQ_MEZ", "AU_SAQ_FIN", "AU_SC_MIX", "AU_GATE_MEZ", "AU_GATE_MIX", "AU_OIL_PMP",
                          "AUX_MAN_MIX", "AUX_MAN_SQMZ", "AUX_MAN_SQFN", "AUX_MAN_SCMX", "AUX_MAN_GATE", "AUX_MAN_MXG", "AUX_MAN_OIL"):
                    r[k] = False
            elif symbol == "RESUME_BTN":
                if int(r["AUTO_STEP"]) == 30:
                    r["POST_ADD_WT"] = r["ACT_WEIGHT"]
                    r["MANUAL_ADD_W"] = max(0, r["POST_ADD_WT"] - r["FINAL_BCH_WT"])
                    r["WAIT_ADD_LMP"] = False
                    r["AUTO_STEP"] = 35
            elif symbol == "ACK_ALM_BTN":
                for alm in ("ALM_OVER_WT", "ALM_UNDER_WT", "ALM_FEED_TMO", "ALM_DUMP_TMO", "ALM_MAX_CAP"):
                    r[alm] = False
                r["MUTE_BTN"] = False
            elif symbol == "MUTE_BTN":
                r["MUTE_BTN"] = not bool(r["MUTE_BTN"])
            elif symbol == "ZERO_SCL_BTN":
                if not r["Q_GATE_MEZ"] and r["ACT_WEIGHT"] <= r["EMPTY_WT_SP"] * 2:
                    r["ACT_WEIGHT"] = 0
                    r["BCH_ZERO_OK"] = True
            elif symbol == "RST_CNT_BTN":
                r["BATCH_COUNT"] = 0
            elif symbol == "RST_DONE_BTN":
                r["DONE_BCH_CNT"] = 0
                r["WEIGH_BCH_CNT"] = 0
                r["BCH_TGT_DONE"] = False
            elif symbol == "RST_INFL_BTN":
                r["INFLIGHT_WT"] = r["DEF_INFL_SP"]
            elif symbol.startswith("SW_"):
                if r["AUTO_MODE"]:
                    raise RuntimeError("لا يمكن التشغيل اليدوي في الوضع الأوتوماتيكي")
                aux_map = {
                    "SW_MIXER": ("AUX_MAN_MIX", "MAN_OK_MIX"),
                    "SW_SAQ_MEZ": ("AUX_MAN_SQMZ", "MAN_OK_SQMZ"),
                    "SW_SAQ_FIN": ("AUX_MAN_SQFN", "MAN_OK_SQFN"),
                    "SW_SC_MIX": ("AUX_MAN_SCMX", "MAN_OK_SCMX"),
                    "SW_GATE_MEZ": ("AUX_MAN_GATE", "MAN_OK_GATE"),
                    "SW_GATE_MIX": ("AUX_MAN_MXG", "MAN_OK_MXG"),
                    "SW_OIL_PMP": ("AUX_MAN_OIL", "MAN_OK_OIL"),
                }
                aux, ok_tag = aux_map[symbol]
                if r[aux]:
                    r[aux] = False
                elif r[ok_tag]:
                    r[aux] = True
            self._recompute_permissives()
            return {"ok": True, "symbol": symbol, "simulated": True}

        if symbol in WRITABLE_TOGGLE_COILS:
            bval = bool(value)
            if symbol == "AUTO_MODE" and bval != bool(r["AUTO_MODE"]):
                r["SYS_RUN"] = False
                for k in ("AUX_MAN_MIX", "AUX_MAN_SQMZ", "AUX_MAN_SQFN", "AUX_MAN_SCMX", "AUX_MAN_GATE", "AUX_MAN_MXG", "AUX_MAN_OIL"):
                    r[k] = False
            r[symbol] = bval
            self._recompute_permissives()
            return {"ok": True, "symbol": symbol, "written": bval, "confirmed": True, "simulated": True}

        if symbol in WRITABLE_SETPOINT_REGISTERS:
            raw_v = int(round(float(value) / sp.scale_factor))
            r[symbol] = raw_v
            self._recompute_permissives()
            return {"ok": True, "symbol": symbol, "written_engineering": value, "confirmed": True, "simulated": True}

        raise PermissionError(f"Unsupported write on {symbol}")

    def inject_fault(self, input_tag: str, active: bool) -> None:
        """Simulator-only helper to test E-STOP, Overloads & Scale Faults."""
        allowed = {"I_ESTOP", "OV_MIXER", "OV_SAQ_MEZ", "OV_SAQ_FIN", "OV_SC_MIX", "OV_OIL_PMP", "ALM_MB_SCALE"}
        if input_tag not in allowed:
            raise ValueError(f"Unsupported simulated fault tag: {input_tag}")
        self.raw[input_tag] = bool(active)
        self._recompute_permissives()

    def snapshot(self) -> dict[str, Any]:
        values = {sym: format_scaled_value(self.raw[sym], sp) for sym, sp in self._specs.items()}
        return {
            "values": values,
            "raw": dict(self.raw),
            "latency_ms": 1.2,
            "sampled_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "data_source": "SIMULATION",
            "is_simulated": True,
        }


class EmbeddedKincoModbusServer:
    """Real Modbus TCP Server exposing a KincoPLCSimulator over TCP using PyModbus SimDevice/SimData."""

    def __init__(self, host: str = "127.0.0.1", port: int = 15020, simulator: KincoPLCSimulator | None = None) -> None:
        self.host = host
        self.port = port
        self.sim = simulator or KincoPLCSimulator()
        self.sim_device = SimDevice(
            id=1,
            simdata=(
                [SimData(0, values=[False] * 6000, datatype=DataType.BITS)],
                [SimData(0, values=[False] * 64, datatype=DataType.BITS)],
                [SimData(0, values=[0] * 1000, datatype=DataType.REGISTERS)],
                [SimData(0, values=[0] * 64, datatype=DataType.REGISTERS)],
            ),
        )
        self._server: ModbusTcpServer | None = None
        self._sync_task: asyncio.Task | None = None
        self._serve_task: asyncio.Task | None = None

    async def sync_from_sim(self, word_order: str = "CDAB") -> None:
        if self._server is None:
            return
        ctx = self._server.context
        for sym, sp in self.sim._specs.items():
            raw = self.sim.raw[sym]
            if sp.area == "I":
                await ctx.async_setValues(1, 2, sp.modbus_address, [bool(raw)])
            elif sp.area in ("Q", "M"):
                await ctx.async_setValues(1, 1, sp.modbus_address, [bool(raw)])
            elif sp.area == "VW":
                await ctx.async_setValues(1, 3, sp.modbus_address, [s16_to_u16(int(raw))])
            elif sp.area == "VD":
                r0, r1 = encode_dint32(int(raw), word_order)
                await ctx.async_setValues(1, 3, sp.modbus_address, [r0, r1])

    async def pull_writes_to_sim(self, word_order: str = "CDAB") -> None:
        if self._server is None:
            return
        ctx = self._server.context
        for sym, sp in self.sim._specs.items():
            if sp.access_mode != "RW":
                continue
            if sp.area == "M":
                vals = await ctx.async_getValues(1, 1, sp.modbus_address, 1)
                val = bool(vals[0]) if isinstance(vals, list) else False
                if sym in WRITABLE_MOMENTARY_COILS and val:
                    self.sim.apply_write(sym, True)
                    await ctx.async_setValues(1, 1, sp.modbus_address, [False])
                elif sym in WRITABLE_TOGGLE_COILS:
                    self.sim.raw[sym] = val
            elif sp.area == "VW":
                vals = await ctx.async_getValues(1, 3, sp.modbus_address, 1)
                if isinstance(vals, list):
                    self.sim.raw[sym] = u16_to_s16(vals[0])
            elif sp.area == "VD":
                vals = await ctx.async_getValues(1, 3, sp.modbus_address, 2)
                if isinstance(vals, list) and len(vals) >= 2:
                    self.sim.raw[sym] = decode_dint32(vals[0], vals[1], word_order)

    async def _loop(self) -> None:
        while True:
            await self.pull_writes_to_sim()
            self.sim.step(0.1)
            await self.sync_from_sim()
            await asyncio.sleep(0.1)

    async def start(self) -> None:
        self._server = ModbusTcpServer(self.sim_device, address=(self.host, self.port))
        await self.sync_from_sim()
        self._serve_task = asyncio.create_task(self._server.serve_forever())
        self._sync_task = asyncio.create_task(self._loop())
        await asyncio.sleep(0.15)

    async def stop(self) -> None:
        if self._sync_task:
            self._sync_task.cancel()
        if self._server:
            await self._server.shutdown()
        if self._serve_task:
            self._serve_task.cancel()
