"""Dữ liệu dự án TKB: cấu trúc, giá trị mặc định, đọc/ghi file, dữ liệu mẫu."""
from __future__ import annotations

import copy
import json
import os

SHIFT_NAMES = {"S": "Sáng", "C": "Chiều"}

# Khoá nguyện vọng -> mô tả (theo thứ tự ưu tiên mặc định)
PREF_LABELS = {
    "gvcn_days": "GVCN có tiết dạy lớp chủ nhiệm vào thứ 2, thứ 6",
    "con_nho": "Con nhỏ: tối đa 3 tiết/buổi",
    "no_last_c": "Con nhỏ: tránh tiết cuối buổi chiều",
    "o_xa": "Nhà xa: hạn chế ngày dạy cả 2 buổi",
    "no_t1": "Nhà xa/con nhỏ: tránh tiết 1",
    "day_load": "Không dồn quá nhiều tiết vào một ngày",
    "days": "Số ngày lên trường hợp lý theo số tiết",
    "s5c1": "Sáng dạy tiết 5 thì chiều không dạy tiết 1",
    "no_gap": "Hạn chế tiết trống giữa buổi",
    "load34": "Mỗi buổi dạy 3–4 tiết",
    "sessions": "Mỗi giáo viên dạy 5–6 buổi/tuần (~20 tiết)",
}
DEFAULT_PRIORITY = list(PREF_LABELS.keys())
# Trọng số cố định (phần mềm tự tối ưu, người dùng không cần chỉnh)
WEIGHTS = {"gvcn_days": 300, "con_nho": 120, "o_xa": 60, "day_load": 40, "days": 45, "s5c1": 30, "no_t1": 20,
           "no_last_c": 20, "no_gap": 20, "load34": 4, "sessions": 55, "edge": 3}
PRIORITY_WEIGHTS = [300, 120, 60, 45, 30, 20, 8, 4]

DEFAULT_TEACHER_PREFS = {"con_nho": False, "o_xa": False}
TEACHER_PREF_KEYS = ["o_xa", "con_nho"]
TEACHER_PREF_HEADERS = {"o_xa": "Nhà xa", "con_nho": "Con nhỏ"}


def effective_prefs(t: dict) -> dict:
    """Từ 2 ô tick (con nhỏ, nhà xa) suy ra các quy tắc áp dụng cho GV."""
    pr = t.get("prefs", {})
    cn, ox = bool(pr.get("con_nho")), bool(pr.get("o_xa"))
    return {"con_nho": cn, "o_xa": ox, "no_t1_s": cn or ox, "no_t1_c": ox, "no_last_c": cn,
            "s5c1": True, "load34": True, "no_gap": True, "days": True}


def target_days(t: dict, load: int, ndays: int, is_gvcn: bool) -> int:
    """Số ngày lên trường hợp lý: số tiết ÷ 4 (nhà xa ÷5, con nhỏ ÷3), làm tròn lên."""
    pr = t.get("prefs", {})
    k = 3 if pr.get("con_nho") else (5 if pr.get("o_xa") else 4)
    tg = -(-int(load) // k) if load else 0
    if is_gvcn:
        tg = max(tg, 2)
    return max(min(tg, ndays), 1 if load else 0)


def day_cap(load: int, ndays: int) -> int:
    """Số tiết/ngày coi là vừa phải: trung bình mỗi ngày (làm tròn lên) + 1, ít nhất 4.
    VD 18 tiết/5 ngày -> 5 tiết/ngày; 14 tiết -> 4 tiết/ngày. Tính cả sáng lẫn chiều và tiết chào cờ/sinh hoạt."""
    return max(4, -(-int(load) // max(int(ndays), 1)) + 1)


DOUBLE_MODES = {
    "khong": "Mỗi ngày tối đa 1 tiết",
    "lien_1": "Đúng 1 lần 2 tiết liền/tuần",
    "cach": "Được 2 tiết/buổi nhưng không liền nhau",
    "kep": "Luôn 2 tiết liền (tiết kép)",
    "mot_buoi": "Học hết trong 1 buổi (liền nhau)",
}
_OLD_DOUBLE = {"bat_buoc": "lien_1", "uu_tien": "cach"}
RESOURCES = {"": "Không", "tin": "Phòng Tin", "san": "Sân thể dục"}


def other_shift(s: str) -> str:
    return "C" if s == "S" else "S"


def day_name(d: int) -> str:
    return f"Thứ {d}"


def empty_project() -> dict:
    return {
        "version": 1,
        "school": "",
        "year": "2026 - 2027",
        "days": 5,                 # 5: Thứ 2–6, 6: Thứ 2–7
        "max_periods": 5,          # số tiết tối đa mỗi buổi
        "min_main_lessons": 4,     # buổi chính học ít nhất mấy tiết
        "max_trai": 3,             # trái buổi tối đa mấy tiết
        "room_tin": 1,
        "san": 2,
        "time_limit": 120,
        "min_sessions": 5,
        "max_sessions": 6,
        "grades": [
            {"name": "6", "shift": "C", "classes": []},
            {"name": "7", "shift": "C", "classes": []},
            {"name": "8", "shift": "S", "classes": []},
            {"name": "9", "shift": "S", "classes": []},
        ],
        "fixed": default_fixed(),
        # ngày đặc biệt: {"day", "min_main", "max_main", "allow_trai"}
        "day_rules": [],
        "gvcn_days": [2, 6],       # ngày GVCN phải có tiết dạy lớp mình
        "subjects": default_subjects(),
        "teachers": [],
        "assign": [],
        "priority": list(DEFAULT_PRIORITY),
        "result": None,
    }


def default_fixed() -> list:
    return [
        {"day": 2, "shift": "S", "period": 1, "label": "Chào cờ", "gvcn": True},
        {"day": 2, "shift": "C", "period": 5, "label": "SH dưới cờ", "gvcn": True},
        {"day": 6, "shift": "S", "period": 5, "label": "SH lớp", "gvcn": True},
        {"day": 6, "shift": "C", "period": 5, "label": "SH lớp", "gvcn": True},
    ]


def _subj(name, n, trai=(), double="khong", resource="", per=None):
    periods = {g: n for g in ("6", "7", "8", "9")}
    if per:
        periods.update(per)
    return {"name": name, "periods": periods, "trai_grades": list(trai),
            "double": double, "resource": resource}


def default_subjects() -> list:
    """Số tiết tham khảo theo chương trình GDPT 2018 (nhà trường sửa lại cho đúng)."""
    all_g = ("6", "7", "8", "9")
    return [
        _subj("Toán", 4, double="cach"),
        _subj("Ngữ văn", 4, double="lien_1"),
        _subj("Tiếng Anh", 3),
        _subj("KHTN", 4),
        _subj("Lịch sử", 2),
        _subj("Địa lí", 1),
        _subj("GDCD", 1),
        _subj("Công nghệ", 1),
        _subj("Âm nhạc", 1),
        _subj("Mĩ thuật", 1),
        _subj("Tin học", 1, trai=("6", "7"), resource="tin"),
        _subj("Thể dục", 2, trai=all_g, double="kep", resource="san"),
        _subj("HĐTN", 3, trai=all_g, double="mot_buoi"),
        _subj("GDĐP", 1, trai=all_g),
    ]


def normalize(p: dict) -> dict:
    """Bổ sung khoá thiếu khi mở file cũ."""
    base = empty_project()
    for k, v in base.items():
        if k not in p:
            p[k] = copy.deepcopy(v)
    for t in p["teachers"]:
        old = t.get("prefs", {})
        t["prefs"] = {"con_nho": bool(old.get("con_nho")), "o_xa": bool(old.get("o_xa"))}
        t.setdefault("gvcn", "")
        t.setdefault("busy", [])
    for s in p["subjects"]:
        s.setdefault("trai_grades", [])
        s.setdefault("double", "khong")
        s.setdefault("resource", "")
        s.setdefault("periods", {})
        s["double"] = _OLD_DOUBLE.get(s["double"], s["double"])
        if s["double"] not in DOUBLE_MODES:
            s["double"] = "khong"
    pr = [k for k in p.get("priority") or [] if k in PREF_LABELS]
    for k in DEFAULT_PRIORITY:
        if k not in pr:
            pr.insert(min(DEFAULT_PRIORITY.index(k), len(pr)), k)
    p["priority"] = pr
    return p


def load(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return normalize(json.load(f))


def save(p: dict, path: str) -> None:
    """Ghi ra file tạm rồi mới thay file thật: mất điện/treo máy giữa chừng không làm hỏng file đang có."""
    tmp = f"{path}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(p, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def days_list(p: dict) -> list:
    return list(range(2, 2 + int(p["days"])))


def all_classes(p: dict) -> list:
    """[(tên lớp, khối, ca chính)]"""
    out = []
    for g in p["grades"]:
        for c in g["classes"]:
            out.append((c, g["name"], g["shift"]))
    return out


def gen_class_names(grade: str, n: int) -> list:
    return [f"{grade}A{i}" for i in range(1, n + 1)]


def parse_busy(text: str) -> list:
    """'2S, 4C' -> ['2S','4C']  (Thứ 2 sáng, Thứ 4 chiều)."""
    out = []
    for tok in text.replace(";", ",").replace(" ", ",").split(","):
        tok = tok.strip().upper()
        if len(tok) >= 2 and tok[:-1].isdigit() and tok[-1] in "SC":
            out.append(tok)
    return out


def short_name(full: str) -> str:
    parts = full.split()
    return parts[-1] if parts else full


# ---------------------------------------------------------------- dữ liệu mẫu
def sample_project() -> dict:
    p = empty_project()
    p["school"] = "TRƯỜNG THCS MẪU"
    for g in p["grades"]:
        g["classes"] = gen_class_names(g["name"], 4)
    classes = [c for c, _, _ in all_classes(p)]
    by_grade = {g["name"]: g["classes"] for g in p["grades"]}

    teachers = []
    assign = []
    gvcn_pool = list(classes)

    def add(name, subject, cls, prefs=None, busy=None):
        t = {"name": name, "gvcn": "", "prefs": dict(DEFAULT_TEACHER_PREFS), "busy": busy or []}
        if prefs:
            t["prefs"].update(prefs)
        teachers.append(t)
        assign.append({"teacher": name, "subject": subject, "classes": list(cls)})
        return t

    ho = ["Nguyễn Thị", "Trần Văn", "Lê Thị", "Phạm Văn", "Hoàng Thị", "Võ Văn", "Đặng Thị", "Bùi Văn"]
    ten = iter(["Hoa", "Nam", "Lan", "Hùng", "Mai", "Tuấn", "Hương", "Dũng", "Thu", "Minh", "Yến", "Sơn",
                "Hạnh", "Phúc", "Trang", "Long", "Nga", "Quang", "Vân", "Bình", "Thảo", "Cường", "Liên",
                "Hải", "My", "Khoa", "Ngọc", "Tâm", "Oanh", "Đức", "Huyền", "Thắng"])
    k = [0]

    def nm():
        k[0] += 1
        return f"{ho[k[0] % len(ho)]} {next(ten)}"

    g6, g7, g8, g9 = by_grade["6"], by_grade["7"], by_grade["8"], by_grade["9"]
    # 4 lớp/khối -> mỗi GV môn chính dạy 4 lớp
    for subj in ("Toán", "Ngữ văn", "KHTN"):
        add(nm(), subj, g6, prefs={"con_nho": subj == "Ngữ văn"})
        add(nm(), subj, g7)
        add(nm(), subj, g8, prefs={"o_xa": subj == "Toán", "no_t1_s": subj == "Toán"})
        add(nm(), subj, g9)
    add(nm(), "Tiếng Anh", g6 + g7[:1])
    add(nm(), "Tiếng Anh", g7[1:] + g8[:2])
    add(nm(), "Tiếng Anh", g8[2:] + g9, prefs={"o_xa": True})
    add(nm(), "Lịch sử", g6 + g7)
    add(nm(), "Lịch sử", g8 + g9)
    add(nm(), "Địa lí", classes)
    add(nm(), "GDCD", classes, prefs={"con_nho": True})
    add(nm(), "Công nghệ", classes)
    add(nm(), "Âm nhạc", classes)
    add(nm(), "Mĩ thuật", classes)
    add(nm(), "Tin học", classes)
    add(nm(), "Thể dục", g6 + g7)
    add(nm(), "Thể dục", g8 + g9)
    add(nm(), "GDĐP", classes, prefs={"no_t1_c": True})

    # GV chủ nhiệm: mỗi lớp 1 GV dạy lớp đó, dạy luôn HĐTN của lớp
    used = set()
    for c in gvcn_pool:
        for t, a in zip(teachers, assign):
            if c in a["classes"] and t["name"] not in used and a["subject"] in ("Toán", "Ngữ văn", "KHTN", "Tiếng Anh"):
                t["gvcn"] = c
                used.add(t["name"])
                break
    for t in teachers:
        if t["gvcn"]:
            assign.append({"teacher": t["name"], "subject": "HĐTN", "classes": [t["gvcn"]]})
    # lớp chưa có GVCN -> GV Lịch sử/GDCD... nhận
    rest = [c for c in classes if c not in {t["gvcn"] for t in teachers}]
    for c in rest:
        for t in teachers:
            if not t["gvcn"]:
                t["gvcn"] = c
                assign.append({"teacher": t["name"], "subject": "HĐTN", "classes": [c]})
                break
    teachers[5]["busy"] = ["4C"]
    p["teachers"] = teachers
    p["assign"] = assign
    return p
