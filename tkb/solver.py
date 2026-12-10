"""Kiểm tra dữ liệu, xếp TKB bằng OR-Tools CP-SAT, đánh giá nguyện vọng."""
from __future__ import annotations

import os
import re
import threading
import time
from collections import defaultdict

from ortools.sat.python import cp_model

from .model import (PREF_LABELS, WEIGHTS, SHIFT_NAMES, all_classes, day_cap, days_list, effective_prefs,
                    other_shift, target_days)


# ------------------------------------------------------------------ chuẩn bị
class Ctx:
    """Dữ liệu đã chuẩn hoá để xếp và đánh giá."""

    def __init__(self, p: dict):
        self.p = p
        self.days = days_list(p)
        self.P = int(p["max_periods"])
        self.periods = list(range(1, self.P + 1))
        self.classes = all_classes(p)
        self.cls_grade = {c: g for c, g, _ in self.classes}
        self.cls_shift = {c: s for c, _, s in self.classes}
        self.subj = {s["name"]: s for s in p["subjects"]}
        self.teachers = {t["name"]: t for t in p["teachers"]}
        self.gvcn_of = {}  # lớp -> GV
        for t in p["teachers"]:
            if t.get("gvcn"):
                self.gvcn_of.setdefault(t["gvcn"], t["name"])
        self.owner = {}
        for a in p["assign"]:
            for c in a["classes"]:
                self.owner.setdefault((c, a["subject"]), a["teacher"])
        # tiết cố định
        self.fixed = [f for f in p["fixed"] if f["day"] in self.days and 1 <= f["period"] <= self.P]

    def day_rule(self, d: int):
        """(ít nhất, nhiều nhất) tiết buổi chính và có cho học trái buổi ngày d không."""
        for r in self.p.get("day_rules", []):
            if int(r["day"]) == d:
                return int(r["min_main"]), int(r["max_main"]), bool(r.get("allow_trai", True))
        return int(self.p["min_main_lessons"]), self.P, True

    def lesson_shift(self, c: str, s: str) -> str:
        ms = self.cls_shift[c]
        return other_shift(ms) if self.cls_grade[c] in self.subj[s].get("trai_grades", []) else ms

    def n_periods(self, c: str, s: str) -> int:
        try:
            return int(self.subj[s]["periods"].get(self.cls_grade[c], 0) or 0)
        except (TypeError, ValueError):
            return 0

    def class_fixed(self, c: str) -> dict:
        """{(day, shift, period): label} của lớp."""
        ms = self.cls_shift[c]
        return {(f["day"], ms, f["period"]): f["label"] for f in self.fixed if f["shift"] == ms}

    def teacher_fixed(self, t: str) -> dict:
        tt = self.teachers.get(t)
        if not tt or not tt.get("gvcn") or tt["gvcn"] not in self.cls_shift:
            return {}
        c = tt["gvcn"]
        ms = self.cls_shift[c]
        return {(f["day"], ms, f["period"]): f"{f['label']} {c}" for f in self.fixed
                if f["shift"] == ms and f.get("gvcn", True)}

    def groups(self):
        """[(lớp, môn, GV, số tiết, ca)] cho mọi môn có tiết."""
        out = []
        for c, _, _ in self.classes:
            for s in self.subj:
                n = self.n_periods(c, s)
                if n > 0:
                    out.append((c, s, self.owner.get((c, s)), n, self.lesson_shift(c, s)))
        return out


# ------------------------------------------------------------------ kiểm tra
def check(p: dict):
    """Trả về (lỗi, cảnh báo). Có lỗi thì không xếp được."""
    errs, warns = [], []
    ctx = Ctx(p)
    names = [c for c, _, _ in ctx.classes]
    if not names:
        errs.append("Chưa có lớp nào. Hãy đưa file vào ở Bước 1 (hoặc Bước 4 → Chỉnh nâng cao để nhập lớp).")
        return errs, warns
    dup = {c for c in names if names.count(c) > 1}
    if dup:
        errs.append("Trùng tên lớp: " + ", ".join(sorted(dup)))
    tnames = [t["name"] for t in p["teachers"]]
    dupt = {t for t in tnames if tnames.count(t) > 1}
    if dupt:
        errs.append("Trùng tên giáo viên: " + ", ".join(sorted(dupt)))

    seen = {}
    for a in p["assign"]:
        if a["teacher"] not in ctx.teachers:
            errs.append(f"Phân công: không có giáo viên '{a['teacher']}' trong danh sách giáo viên.")
        if a["subject"] not in ctx.subj:
            errs.append(f"Phân công của {a['teacher']}: không có môn '{a['subject']}'.")
        for c in a["classes"]:
            if c not in ctx.cls_shift:
                errs.append(f"Phân công của {a['teacher']} ({a['subject']}): không có lớp '{c}'.")
                continue
            key = (c, a["subject"])
            if key in seen and seen[key] != a["teacher"]:
                errs.append(f"Lớp {c} môn {a['subject']} được phân cho 2 người: {seen[key]} và {a['teacher']}.")
            seen[key] = a["teacher"]
            if a["subject"] in ctx.subj and ctx.n_periods(c, a["subject"]) == 0:
                warns.append(f"{a['teacher']} được phân dạy {a['subject']} lớp {c} nhưng khối {ctx.cls_grade[c]} có 0 tiết môn này.")

    gv = defaultdict(list)
    for t in p["teachers"]:
        if t.get("gvcn"):
            if t["gvcn"] not in ctx.cls_shift:
                errs.append(f"{t['name']} chủ nhiệm lớp '{t['gvcn']}' nhưng không có lớp này.")
            gv[t["gvcn"]].append(t["name"])
    for c, ts in gv.items():
        if len(ts) > 1:
            errs.append(f"Lớp {c} có 2 GV chủ nhiệm: {', '.join(ts)}.")
    for c in names:
        if c not in gv:
            warns.append(f"Lớp {c} chưa có GV chủ nhiệm (tiết sinh hoạt sẽ không ghi tên GV).")

    D, P = len(ctx.days), ctx.P
    minm, maxt = int(p["min_main_lessons"]), int(p["max_trai"])
    load = defaultdict(int)
    res_load = defaultdict(int)
    for c, s, t, n, sh in ctx.groups():
        if not t:
            errs.append(f"Lớp {c} chưa có giáo viên dạy {s}.")
        else:
            load[t] += n
        mode = ctx.subj[s].get("double", "khong")
        if mode == "khong" and n > D:
            errs.append(f"Môn {s} khối {ctx.cls_grade[c]} có {n} tiết/tuần > {D} ngày, phải cho phép tiết đôi.")
        if mode == "mot_buoi" and n > (maxt if sh != ctx.cls_shift[c] else P):
            errs.append(f"Môn {s} khối {ctx.cls_grade[c]} học hết {n} tiết trong 1 buổi, vượt số tiết tối đa của buổi.")
        if mode == "kep" and n % 2:
            errs.append(f"Môn {s} khối {ctx.cls_grade[c]} học tiết kép nhưng số tiết/tuần ({n}) là số lẻ.")
        if n > 2 * D:
            errs.append(f"Môn {s} khối {ctx.cls_grade[c]} quá nhiều tiết ({n}).")
        r = ctx.subj[s].get("resource", "")
        if r:
            res_load[(r, sh)] += n

    for c, g, ms in ctx.classes:
        fx = ctx.class_fixed(c)
        main = sum(n for cc, s, t, n, sh in ctx.groups() if cc == c and sh == ms)
        trai = sum(n for cc, s, t, n, sh in ctx.groups() if cc == c and sh != ms)
        cap = sum(min(P - sum(1 for (d, _, _) in fx if d == dd), ctx.day_rule(dd)[1]) for dd in ctx.days)
        need = sum(ctx.day_rule(dd)[0] for dd in ctx.days)
        if main > cap:
            errs.append(f"Lớp {c}: {main} tiết buổi chính nhưng chỉ có {cap} chỗ trống trong tuần "
                        f"(theo số tiết tối đa mỗi buổi, đã trừ chào cờ/sinh hoạt và ngày học ít tiết).")
        if main < need:
            errs.append(f"Lớp {c}: chỉ có {main} tiết buổi chính, không đủ để mỗi buổi học đủ số tiết tối thiểu "
                        f"(cần {need}). Giảm 'buổi chính học ít nhất' ở Bước 4 → Chỉnh nâng cao.")
        ntrai = sum(1 for dd in ctx.days if ctx.day_rule(dd)[2])
        if trai > ntrai * maxt:
            errs.append(f"Lớp {c}: {trai} tiết trái buổi, vượt {ntrai} buổi × {maxt} tiết.")

    sh_load = defaultdict(int)
    has_trai = set()
    for c, s, t, n, sh in ctx.groups():
        if t:
            sh_load[(t, sh)] += n
            if sh != ctx.cls_shift[c]:
                has_trai.add((t, sh))
    for (t, sh), n in sh_load.items():
        tt = ctx.teachers.get(t)
        if tt and tt.get("prefs", {}).get("con_nho") and n > 3 * D:
            warns.append(f"{t} (nuôi con nhỏ) có {n} tiết buổi {SHIFT_NAMES[sh].lower()}, nhưng {D} buổi × 3 tiết "
                         f"chỉ được {3 * D} tiết → chắc chắn có buổi phải dạy hơn 3 tiết. "
                         f"Nên chuyển bớt lớp cho GV khác hoặc phân thêm lớp ở buổi còn lại.")
    gdays = [d for d in p.get("gvcn_days", []) if d in ctx.days]
    if gdays:
        for c, t in ctx.gvcn_of.items():
            ndays = 0
            for cc, s, tt, n, sh in ctx.groups():
                if cc == c and tt == t:
                    mode = ctx.subj[s].get("double", "khong")
                    ndays += 1 if mode in ("mot_buoi",) else (n // 2 if mode == "kep" else n)
            if ndays < len(gdays):
                warns.append(f"{t} chủ nhiệm {c} nhưng chỉ dạy lớp này {ndays} buổi/tuần → không thể có tiết "
                             f"vào đủ các ngày {', '.join(_d(d) for d in gdays)}.")
    # nghỉ 1 ngày/tuần có khả thi không
    fixed_sd = defaultdict(int)
    for f in ctx.fixed:
        fixed_sd[(f["day"], f["shift"])] = max(fixed_sd[(f["day"], f["shift"])], 1)
    for t, tt in ctx.teachers.items():
        if not tt.get("prefs", {}).get("day_off") or t not in load:
            continue
        tf = ctx.teacher_fixed(t)
        busy = set(tt.get("busy", []))
        fixed_days = {d for (d, _, _) in tf}

        def avail(d, sh):
            if f"{d}{sh}" in busy:
                return 0
            if (t, sh) in has_trai:
                return P if ctx.day_rule(d)[2] else 0
            return min(P - fixed_sd[(d, sh)], ctx.day_rule(d)[1])
        ok = False
        for off in ctx.days:
            if off in fixed_days:
                continue
            if all(sh_load.get((t, sh), 0) <= sum(avail(d, sh) for d in ctx.days if d != off) for sh in ("S", "C")):
                ok = True
                break
        if not ok:
            why = " là GV chủ nhiệm (phải có mặt thứ 2 và thứ 6) và" if fixed_days else ""
            warns.append(f"{t}{why} dạy {load[t]} tiết/tuần → không đủ chỗ để xếp nghỉ 1 ngày.")
    for t, n in load.items():
        tt = ctx.teachers.get(t)
        if not tt:
            continue
        avail = D * 2 * P - len(tt.get("busy", [])) * P - len(ctx.teacher_fixed(t))
        if n > avail:
            errs.append(f"{t} có {n} tiết/tuần, vượt số tiết còn trống ({avail}).")
        if n > 30:
            warns.append(f"{t} dạy {n} tiết/tuần, khá nhiều.")
    caps = {"tin": int(p.get("room_tin", 1)), "san": int(p.get("san", 2))}
    for (r, sh), n in res_load.items():
        cap = caps.get(r, 1) * D * P
        if n > cap:
            label = "Phòng Tin" if r == "tin" else "Sân thể dục"
            errs.append(f"{label} buổi {SHIFT_NAMES[sh].lower()}: cần {n} lượt nhưng chỉ có {cap}.")
    for t in p["teachers"]:
        if t["name"] not in load and not t.get("gvcn"):
            warns.append(f"{t['name']} chưa được phân công dạy lớp nào.")
    return errs, warns


# ------------------------------------------------------------------ xếp lịch
def _add(m, ct):
    """Thêm ràng buộc, bỏ qua biểu thức hằng đúng."""
    if isinstance(ct, bool):
        if not ct:
            raise ValueError("Ràng buộc hằng sai")
        return
    m.Add(ct)


STALL_SECONDS = 45      # tự dừng khi trong ngần này giây điểm phạt giảm chưa tới STALL_RATIO
STALL_RATIO = 0.01
PIN_WEIGHT = 20000      # phạt khi không giữ được 1 tiết ghim (lớn hơn mọi nguyện vọng cộng lại của vài chục GV)
_BEST_RE = re.compile(r"^#(\d+)\s+([\d.]+)s\s+best:(-?\d+)")


def _lkey(L: dict):
    return (L["class"], L["subject"], L["day"], L["period"])


def solve(p: dict, log=None, stop=None, info=None, keep=None) -> dict:
    """Xếp TKB. Trả về dict kết quả (status, lessons, ...).
    info: dict được cập nhật trong lúc chạy {"n": số phương án, "best": điểm phạt, "t": giây} để giao diện hiển thị.
    keep: TKB hiện có (list tiết) -> dùng làm điểm xuất phát; tiết nào có "pin" thì giữ nguyên chỗ."""
    ctx = Ctx(p)
    m = cp_model.CpModel()
    D, P, days, periods = len(ctx.days), ctx.P, ctx.days, ctx.periods
    shifts = ("S", "C")
    def W(key):
        return WEIGHTS.get(key, 1)

    x = {}  # (c, s, d, p) -> var
    cls_occ = defaultdict(list)    # (c, d, sh, p)
    t_occ = defaultdict(list)      # (t, d, sh, p)
    res_occ = defaultdict(list)    # (r, d, sh, p)
    meta = {}                      # var key -> (teacher, shift)
    obj = []

    t_fixed = {t: ctx.teacher_fixed(t) for t in ctx.teachers}

    for c, s, t, n, sh in ctx.groups():
        cf = ctx.class_fixed(c)
        busy = set(ctx.teachers[t].get("busy", [])) if t in ctx.teachers else set()
        tf = t_fixed.get(t, {})
        res = ctx.subj[s].get("resource", "")
        per_day = {}
        for d in days:
            vs = {}
            for q in periods:
                if (d, sh, q) in cf or f"{d}{sh}" in busy or (d, sh, q) in tf:
                    continue
                if sh != ctx.cls_shift[c] and not ctx.day_rule(d)[2]:
                    continue
                v = m.NewBoolVar(f"x_{c}_{s}_{d}_{q}")
                x[(c, s, d, q)] = v
                meta[(c, s, d, q)] = (t, sh)
                vs[q] = v
                cls_occ[(c, d, sh, q)].append(v)
                if t:
                    t_occ[(t, d, sh, q)].append(v)
                if res:
                    res_occ[(res, d, sh, q)].append(v)
            per_day[d] = vs
        m.Add(sum(v for vs in per_day.values() for v in vs.values()) == n)

        mode = ctx.subj[s].get("double", "khong")
        if mode == "mot_buoi":                     # cả n tiết trong 1 buổi, liền nhau
            ys = []
            for d, vs in per_day.items():
                y = m.NewBoolVar("")
                m.Add(sum(vs.values()) == n * y)
                qs = sorted(vs)
                for i, a in enumerate(qs):
                    for j in range(i + 1, len(qs)):
                        for k in range(j + 1, len(qs)):
                            m.Add(vs[qs[j]] >= vs[a] + vs[qs[k]] - 1)
                ys.append(y)
            m.Add(sum(ys) == 1)
        doubles = []
        for d, vs in per_day.items():
            if mode == "mot_buoi":
                break
            cnt = sum(vs.values())
            if mode == "khong" or (mode == "lien_1" and n < 2):
                m.Add(cnt <= 1)
                continue
            m.Add(cnt <= 2)
            qs = sorted(vs)
            for i, a in enumerate(qs):
                for b in qs[i + 1:]:
                    if mode in ("lien_1", "kep") and b - a > 1:   # 2 tiết phải liền nhau
                        m.Add(vs[a] + vs[b] <= 1)
                    if mode == "cach" and b - a == 1:       # 2 tiết không được liền nhau
                        m.Add(vs[a] + vs[b] <= 1)
            two = m.NewBoolVar("")
            if mode == "kep":                               # mỗi ngày 0 hoặc 2 tiết liền
                m.Add(cnt == 2 * two)
                continue
            m.Add(cnt == 2).OnlyEnforceIf(two)
            m.Add(cnt <= 1).OnlyEnforceIf(two.Not())
            doubles.append(two)
        if mode == "lien_1" and n >= 2:
            m.Add(sum(doubles) == 1)                       # đúng 1 lần 2 tiết liền / tuần

    # ràng buộc lớp
    minm, maxt = int(p["min_main_lessons"]), int(p["max_trai"])
    for c, g, ms in ctx.classes:
        cf = ctx.class_fixed(c)
        for d in days:
            # buổi chính: các tiết liền nhau từ tiết 1, đủ số tiết tối thiểu
            occ = []
            for q in periods:
                e = sum(cls_occ[(c, d, ms, q)]) + (1 if (d, ms, q) in cf else 0)
                _add(m, e <= 1)
                occ.append(e)
            for i in range(P - 1):
                _add(m, occ[i + 1] <= occ[i])
            dmin, dmax, _ = ctx.day_rule(d)
            nmain = sum(v for q in periods for v in cls_occ[(c, d, ms, q)])
            _add(m, nmain >= dmin)
            _add(m, nmain <= dmax)
            # trái buổi: liền nhau, tối đa maxt tiết
            ts = other_shift(ms)
            tocc = [sum(cls_occ[(c, d, ts, q)]) for q in periods]
            if not any(cls_occ[(c, d, ts, q)] for q in periods):
                continue
            for e in tocc:
                _add(m, e <= 1)
            _add(m, sum(tocc) <= maxt)
            for a in range(P):
                for b in range(a + 1, P):
                    for r in range(b + 1, P):
                        _add(m, tocc[b] >= tocc[a] + tocc[r] - 1)
            used = m.NewBoolVar("")
            for e in tocc:
                m.Add(used >= e)
            obj.append((20, used))

    # tài nguyên
    caps = {"tin": int(p.get("room_tin", 1)), "san": int(p.get("san", 2))}
    for (r, d, sh, q), vs in res_occ.items():
        m.Add(sum(vs) <= caps.get(r, 1))

    # giáo viên
    t_load = defaultdict(int)
    for c, s_, t_, n, sh in ctx.groups():
        if t_:
            t_load[t_] += n
    for t, tt in ctx.teachers.items():
        prefs = effective_prefs(tt)
        tf = t_fixed.get(t, {})
        if not any(t_occ[(t, d, sh, q)] for d in days for sh in shifts for q in periods):
            continue
        taught = {}
        cap = day_cap(t_load.get(t, 0), D)
        for d in days:
            # không dồn quá nhiều tiết vào một ngày (tính cả 2 buổi); vượt càng nhiều phạt càng nặng
            dl = sum(v for sh in shifts for q in periods for v in t_occ[(t, d, sh, q)]) \
                + sum(1 for (dd, _, _) in tf if dd == d)
            for extra_cap in (0, 1):
                ov = m.NewIntVar(0, 2 * P, "")
                m.Add(ov >= dl - cap - extra_cap)
                obj.append((W("day_load"), ov))
            for sh in shifts:
                ys = [sum(t_occ[(t, d, sh, q)]) for q in periods]
                for e in ys:
                    _add(m, e <= 1)
                occ = [ys[i] + (1 if (d, sh, periods[i]) in tf else 0) for i in range(P)]
                load = sum(occ)
                tv = m.NewBoolVar("")
                m.Add(load <= P * tv)
                m.Add(load >= tv)
                taught[(d, sh)] = tv
                if prefs.get("con_nho"):
                    ex = m.NewIntVar(0, P, "")
                    m.Add(ex >= load - 3)
                    obj.append((W("con_nho"), ex))
                if prefs.get("load34"):
                    un = m.NewIntVar(0, 3, "")
                    ov = m.NewIntVar(0, P, "")
                    lb = min(3, ctx.day_rule(d)[1]) if ctx.day_rule(d)[1] > 0 else 3   # ngày học ít tiết: không đòi 3 tiết
                    m.Add(un >= lb * tv - load)
                    m.Add(ov >= load - 4)
                    obj.append((W("load34"), un + ov))
                if prefs.get("no_t1_s") and sh == "S":
                    obj.append((W("no_t1"), ys[0]))
                if prefs.get("no_t1_c") and sh == "C":
                    obj.append((W("no_t1"), ys[0]))
                if prefs.get("no_last_c") and sh == "C":
                    obj.append((W("no_last_c"), ys[P - 1]))
                if prefs.get("no_gap"):
                    for b in range(1, P - 1):
                        h = m.NewBoolVar("")
                        for a in range(b):
                            for r in range(b + 1, P):
                                m.Add(h >= occ[a] + occ[r] - occ[b] - 1)
                        obj.append((W("no_gap"), h))
            if prefs.get("s5c1"):
                s5 = sum(t_occ[(t, d, "S", P)]) + (1 if (d, "S", P) in tf else 0)
                c1 = sum(t_occ[(t, d, "C", 1)]) + (1 if (d, "C", 1) in tf else 0)
                b = m.NewBoolVar("")
                m.Add(b >= s5 + c1 - 1)
                obj.append((W("s5c1"), b))
        # số ngày lên trường hợp lý theo số tiết
        dts = []
        for d in days:
            dt = m.NewBoolVar("")
            m.Add(dt >= taught[(d, "S")])
            m.Add(dt >= taught[(d, "C")])
            dts.append(dt)
        tg = target_days(tt, t_load.get(t, 0), D, bool(tt.get("gvcn")))
        extra = m.NewIntVar(0, D, "")
        m.Add(extra >= sum(dts) - tg)
        obj.append((W("days"), extra))
        # chia đều tiết 1 và tiết cuối
        for q in (1, P):
            cnt = sum(v for d in days for sh in shifts for v in t_occ[(t, d, sh, q)])
            ex = m.NewIntVar(0, 2 * D, "")
            m.Add(ex >= cnt - 2)
            obj.append((W("edge"), ex))
        if prefs.get("o_xa"):
            for d in days:
                both = m.NewBoolVar("")
                m.Add(both >= taught[(d, "S")] + taught[(d, "C")] - 1)
                obj.append((W("o_xa"), both))
        # số buổi dạy: hướng tới [min_sessions, max_sessions] buổi/tuần
        min_ses = int(p.get("min_sessions", 5))
        max_ses = int(p.get("max_sessions", 6))
        n_ses = sum(taught.values())
        ses_over = m.NewIntVar(0, D * 2, "")
        m.Add(ses_over >= n_ses - max_ses)
        obj.append((W("sessions"), ses_over))
        if t_load.get(t, 0) >= min_ses * 3:
            ses_under = m.NewIntVar(0, D * 2, "")
            m.Add(ses_under >= min_ses - n_ses)
            obj.append((W("sessions"), ses_under))

    gdays = [d for d in p.get("gvcn_days", []) if d in days]
    for c, t in ctx.gvcn_of.items():
        own = [v for (cc, s, d, q), v in x.items() if cc == c and meta[(cc, s, d, q)][0] == t]
        if not own:
            continue
        for d in gdays:
            vs = [v for (cc, s, dd, q), v in x.items() if cc == c and dd == d and meta[(cc, s, dd, q)][0] == t]
            miss = m.NewBoolVar("")
            m.Add(sum(vs) + miss >= 1)
            obj.append((W("gvcn_days"), miss))

    # xếp lại từ TKB đang có: các tiết đã ghim được giữ nguyên chỗ, các tiết khác lấy làm điểm xuất phát.
    # Ghim là ràng buộc "gần như bắt buộc" (phạt rất nặng) chứ không cứng tuyệt đối: nếu một tiết ghim phạm quy định
    # bắt buộc (VD tạo tiết trống giữa buổi học của lớp) thì vẫn xếp được, và báo lại tiết nào không giữ được.
    want_pins = set()
    if keep:
        cur = {_lkey(L) for L in keep}
        for k, v in x.items():
            m.AddHint(v, 1 if k in cur else 0)
        want_pins = {_lkey(L) for L in keep if L.get("pin")}
        for k in want_pins:
            if k in x:
                obj.append((PIN_WEIGHT, 1 - x[k]))

    m.Minimize(sum(w * e for w, e in obj) if obj else 0)

    solver = cp_model.CpSolver()
    limit = float(p.get("time_limit", 120))
    solver.parameters.max_time_in_seconds = limit
    solver.parameters.num_search_workers = max(1, min(8, os.cpu_count() or 4))
    if log:
        log(f"Bắt đầu xếp: {len(ctx.classes)} lớp, {len(ctx.teachers)} giáo viên, {len(x)} biến…")
    # Không dùng callback phương án (làm chậm bộ giải nhiều lần). Tiến độ lấy từ dòng log của bộ giải;
    # nút Dừng và việc tự dừng khi hết cải thiện được theo dõi bằng luồng riêng.
    hist = []               # [(giây, điểm phạt)] mỗi lần có phương án tốt hơn
    early = [False]

    def on_log(line):
        mm = _BEST_RE.match(line)
        if mm:
            hist.append((float(mm.group(2)), int(mm.group(3))))
            if info is not None:
                info.update(n=len(hist), best=hist[-1][1], t=hist[-1][0])
    track = info is not None or stop is not None     # chỉ bật khi cần tiến độ/tự dừng (bản đóng gói windowed không có stdout)
    if track:
        solver.parameters.log_search_progress = True
        solver.parameters.log_to_stdout = False
        solver.log_callback = on_log
    done = threading.Event()

    def watch():
        while not done.wait(0.3):
            if stop and stop():
                solver.StopSearch()
                return
            now = time.time() - t0
            old = [b for (ts, b) in list(hist) if ts <= now - STALL_SECONDS]
            if old and old[-1] - hist[-1][1] <= STALL_RATIO * max(hist[-1][1], 1):
                early[0] = True
                solver.StopSearch()
                return
    t0 = time.time()
    threading.Thread(target=watch, daemon=True).start()
    try:
        st = solver.Solve(m)
    finally:
        done.set()
    status = {cp_model.OPTIMAL: "optimal", cp_model.FEASIBLE: "feasible",
              cp_model.INFEASIBLE: "infeasible"}.get(st, "unknown")
    out = {"status": status, "seconds": round(time.time() - t0, 1), "lessons": [],
           "early_stop": early[0], "lost_pins": [], "history": hist[-200:]}
    if st in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        for (c, s, d, q), v in x.items():
            if solver.Value(v):
                t, sh = meta[(c, s, d, q)]
                L = {"class": c, "subject": s, "teacher": t or "", "day": d, "shift": sh, "period": q}
                if (c, s, d, q) in want_pins:
                    L["pin"] = True
                out["lessons"].append(L)
        held = {_lkey(L) for L in out["lessons"] if L.get("pin")}
        out["lost_pins"] = [f"{s} lớp {c} – {_d(d)} tiết {q}" for (c, s, d, q) in sorted(want_pins - held)]
        out["objective"] = int(solver.ObjectiveValue())
    return out


# ------------------------------------------------------------------ đánh giá
def build_tables(p: dict, lessons: list):
    """Trả về (bảng lớp, bảng GV): {tên: {(d, sh, q): (nội dung, phụ)}}."""
    ctx = Ctx(p)
    by_class = defaultdict(dict)
    by_teacher = defaultdict(dict)
    for c, _, _ in ctx.classes:
        for k, lab in ctx.class_fixed(c).items():
            gv = ctx.gvcn_of.get(c, "")
            by_class[c][k] = (lab, gv)
    for t in ctx.teachers:
        for k, lab in ctx.teacher_fixed(t).items():
            by_teacher[t][k] = (lab, "")
    for L in lessons:
        k = (L["day"], L["shift"], L["period"])
        by_class[L["class"]][k] = (L["subject"], L["teacher"])
        if L["teacher"]:
            by_teacher[L["teacher"]][k] = (L["subject"], L["class"])
    return by_class, by_teacher


def evaluate(p: dict, lessons: list) -> dict:
    """Đếm nguyện vọng chưa đạt và thống kê từng GV (dùng cả sau khi sửa tay)."""
    ctx = Ctx(p)
    P, days = ctx.P, ctx.days
    _, by_t = build_tables(p, lessons)
    issues = []
    stats = {}
    for t, tt in ctx.teachers.items():
        prefs = effective_prefs(tt)
        grid = by_t.get(t, {})
        lesson_slots = {(L["day"], L["shift"], L["period"]) for L in lessons if L["teacher"] == t}
        occ = set(grid)
        sessions = 0
        both_days = 0
        for d in days:
            ss = [sh for sh in ("S", "C") if any((d, sh, q) in occ for q in range(1, P + 1))]
            sessions += len(ss)
            if len(ss) == 2:
                both_days += 1
                if prefs.get("o_xa"):
                    issues.append((t, "o_xa", f"{_d(d)}: phải dạy cả sáng và chiều"))
            for sh in ss:
                qs = [q for q in range(1, P + 1) if (d, sh, q) in occ]
                n = len(qs)
                where = f"{_d(d)} {SHIFT_NAMES[sh].lower()}"
                if prefs.get("con_nho") and n > 3:
                    issues.append((t, "con_nho", f"{where}: {n} tiết"))
                gaps = (max(qs) - min(qs) + 1) - n
                if gaps:
                    issues.append((t, "no_gap", f"{where}: {gaps} tiết trống"))
                if (d, sh, 1) in lesson_slots and prefs.get("no_t1_s" if sh == "S" else "no_t1_c"):
                    issues.append((t, "no_t1", f"{where}: dạy tiết 1"))
                if sh == "C" and prefs.get("no_last_c") and (d, sh, P) in lesson_slots:
                    issues.append((t, "no_last_c", f"{where}: dạy tiết {P}"))
            if (d, "S", P) in occ and (d, "C", 1) in occ:
                issues.append((t, "s5c1", f"{_d(d)}: sáng tiết {P}, chiều tiết 1"))
        cap = day_cap(len(lesson_slots), len(days))
        for d in days:
            n = sum(1 for (dd, _, _) in occ if dd == d)
            if n > cap:
                issues.append((t, "day_load", f"{_d(d)}: {n} tiết trong ngày (vừa phải: tối đa {cap})"))
        ndays = sum(1 for d in days if any((d, sh, q) in occ for sh in ("S", "C") for q in range(1, P + 1)))
        tg = target_days(tt, len(lesson_slots), len(days), bool(tt.get("gvcn")))
        if lesson_slots and ndays > tg:
            issues.append((t, "days", f"lên trường {ndays} ngày (hợp lý: {tg} ngày với {len(lesson_slots)} tiết)"))
        min_ses = int(p.get("min_sessions", 5))
        max_ses = int(p.get("max_sessions", 6))
        if sessions > max_ses:
            issues.append((t, "sessions", f"dạy {sessions} buổi/tuần (mục tiêu: {min_ses}–{max_ses} buổi)"))
        elif sessions < min_ses and len(lesson_slots) >= min_ses * 3:
            issues.append((t, "sessions", f"dạy {sessions} buổi/tuần (mục tiêu: {min_ses}–{max_ses} buổi)"))
        stats[t] = {"periods": len(lesson_slots), "sessions": sessions, "both_days": both_days,
                    "days": ndays, "target_days": tg,
                    "off_days": [d for d in days if not any((d, sh, q) in occ for sh in ("S", "C") for q in range(1, P + 1))]}
    # cảnh báo lớp (sau khi sửa tay)
    class_warn = []
    by_c, _ = build_tables(p, lessons)
    for c, g, ms in ctx.classes:
        grid = by_c.get(c, {})
        for d in days:
            qs = [q for q in range(1, P + 1) if (d, ms, q) in grid]
            if qs and qs != list(range(1, len(qs) + 1)):
                class_warn.append(f"Lớp {c} {_d(d)}: buổi chính có tiết trống xen giữa.")
    for c, t in ctx.gvcn_of.items():
        for d in p.get("gvcn_days", []):
            if d in days and not any(L["class"] == c and L["teacher"] == t and L["day"] == d for L in lessons):
                issues.append((t, "gvcn_days", f"{_d(d)}: không có tiết dạy lớp chủ nhiệm {c}"))
    # quy định tiết đôi/kép (có thể bị phá khi đổi chỗ bằng tay)
    per = defaultdict(list)
    for L in lessons:
        per[(L["class"], L["subject"], L["day"])].append(L["period"])
    tot = defaultdict(int)
    dbl = defaultdict(int)
    for (c, s, d), qs in per.items():
        mode = ctx.subj.get(s, {}).get("double", "khong")
        qs.sort()
        tot[(c, s)] += 1
        if len(qs) == 2 and qs[1] - qs[0] == 1:
            dbl[(c, s)] += 1
        bad = ""
        if mode == "khong" and len(qs) > 1:
            bad = f"có {len(qs)} tiết trong ngày"
        elif mode == "cach" and len(qs) == 2 and qs[1] - qs[0] == 1:
            bad = "2 tiết liền nhau (quy định phải cách nhau)"
        elif mode in ("kep", "lien_1") and len(qs) == 2 and qs[1] - qs[0] > 1:
            bad = "2 tiết không liền nhau"
        elif mode == "mot_buoi" and len(qs) != ctx.n_periods(c, s):
            bad = f"bị tách ({len(qs)}/{ctx.n_periods(c, s)} tiết trong ngày), quy định học hết trong 1 buổi"
        elif mode == "kep" and len(qs) == 1:
            bad = "chỉ có 1 tiết (quy định tiết kép)"
        if bad:
            class_warn.append(f"Lớp {c} {_d(d)}: môn {s} {bad}.")
    for (c, s), _ in tot.items():
        if ctx.subj.get(s, {}).get("double") == "lien_1" and dbl[(c, s)] != 1 and ctx.n_periods(c, s) >= 2:
            class_warn.append(f"Lớp {c}: môn {s} có {dbl[(c, s)]} lần 2 tiết liền (quy định đúng 1 lần/tuần).")
    return {"issues": issues, "stats": stats, "class_warn": class_warn}


def _d(d):
    return f"Thứ {d}"


def check_move(p: dict, lessons: list, idx: int, d: int, sh: str, q: int, ignore=()):
    """Kiểm tra chuyển tiết lessons[idx] sang (d, sh, q). Trả về lý do không được, hoặc ''."""
    ctx = Ctx(p)
    L = lessons[idx]
    c, s, t = L["class"], L["subject"], L["teacher"]
    if ctx.lesson_shift(c, s) != sh:
        return f"Môn {s} của lớp {c} phải học buổi {SHIFT_NAMES[ctx.lesson_shift(c, s)].lower()}."
    if (d, sh, q) in ctx.class_fixed(c):
        return "Ô này là tiết cố định (chào cờ/sinh hoạt)."
    tt = ctx.teachers.get(t)
    if tt and f"{d}{sh}" in tt.get("busy", []):
        return f"{t} đã báo bận {_d(d)} {SHIFT_NAMES[sh].lower()}."
    if (d, sh, q) in ctx.teacher_fixed(t):
        return f"{t} có tiết sinh hoạt chủ nhiệm lúc này."
    res = ctx.subj[s].get("resource", "")
    caps = {"tin": int(p.get("room_tin", 1)), "san": int(p.get("san", 2))}
    used = 0
    for j, M in enumerate(lessons):
        if j == idx or j in ignore:
            continue
        if (M["day"], M["shift"], M["period"]) != (d, sh, q):
            continue
        if M["teacher"] == t and t:
            return f"{t} đang dạy lớp {M['class']} vào tiết này."
        if M["class"] == c:
            return f"Lớp {c} đã có tiết {M['subject']}."
        if res and ctx.subj.get(M["subject"], {}).get("resource") == res:
            used += 1
    if res and used >= caps.get(res, 1):
        return ("Phòng Tin" if res == "tin" else "Sân thể dục") + " đã kín vào tiết này."
    return ""
