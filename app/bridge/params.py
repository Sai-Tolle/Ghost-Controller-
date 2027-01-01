"""ParamController: the PARAMETERS window's view of backend/mavlink/params.py.

Edits are STAGED first (shown as pending, nothing is sent), then WRITE sends
them one by one and only clears an edit once the vehicle echoed the new value
back. Anything the vehicle rejected or clamped stays staged with the reason.
Writes are refused while the vehicle is armed.
"""
from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import (
    Property,
    QAbstractListModel,
    QByteArray,
    QModelIndex,
    QObject,
    Qt,
    QTimer,
    QUrl,
    Signal,
    Slot,
)


from app.bridge.param_meta import (
    decode_value as _decode_meta_value,
    get_param_meta as _get_param_meta,
    group_display_label as _group_display_label,
)


def _backend_params():
    # backend/ is put on sys.path by BackendRuntime; tests add it themselves.
    from mavlink import params as P
    return P


def _group_of(name: str) -> str:
    """Prefix before the first "_", instance digits dropped so PX4 BAT1_* /
    BAT2_* sit with BAT_* and SER_TEL1 with SER_."""
    head, sep, _ = name.partition("_")
    if not (sep and head):
        return "MISC"
    stripped = head.rstrip("0123456789")
    return stripped or head


def _local_path(url_or_path: str) -> Path:
    u = QUrl(url_or_path)
    if u.isLocalFile():
        return Path(u.toLocalFile())
    return Path(url_or_path)


class ParamListModel(QAbstractListModel):
    NameRole = Qt.UserRole + 1
    ValueRole = Qt.UserRole + 2
    TypeRole = Qt.UserRole + 3
    PendingRole = Qt.UserRole + 4
    ModifiedRole = Qt.UserRole + 5
    ErrorRole = Qt.UserRole + 6
    IntegerRole = Qt.UserRole + 7
    KeyRole = Qt.UserRole + 8
    CompRole = Qt.UserRole + 9
    CompLabelRole = Qt.UserRole + 10
    SummaryRole = Qt.UserRole + 11
    ControlBadgeRole = Qt.UserRole + 12
    DecodedValueRole = Qt.UserRole + 13
    DecodedPendingRole = Qt.UserRole + 14
    UnitRole = Qt.UserRole + 15
    RebootRole = Qt.UserRole + 16

    def __init__(self, ctl: ParamController) -> None:
        super().__init__()
        self._ctl = ctl
        self._rows: list[str] = []

    def roleNames(self):
        return {
            self.NameRole: QByteArray(b"name"), self.ValueRole: QByteArray(b"value"),
            self.TypeRole: QByteArray(b"ptype"), self.PendingRole: QByteArray(b"pending"),
            self.ModifiedRole: QByteArray(b"modified"), self.ErrorRole: QByteArray(b"error"),
            self.IntegerRole: QByteArray(b"integer"), self.KeyRole: QByteArray(b"key"),
            self.CompRole: QByteArray(b"comp"), self.CompLabelRole: QByteArray(b"compLabel"),
            self.SummaryRole: QByteArray(b"summary"),
            self.ControlBadgeRole: QByteArray(b"controlBadge"),
            self.DecodedValueRole: QByteArray(b"decodedValue"),
            self.DecodedPendingRole: QByteArray(b"decodedPending"),
            self.UnitRole: QByteArray(b"unit"),
            self.RebootRole: QByteArray(b"rebootReq"),
        }

    def rowCount(self, parent=None):
        if parent is None:
            parent = QModelIndex()
        return 0 if parent.isValid() else len(self._rows)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self._rows):
            return None
        key = self._rows[index.row()]
        return self._ctl._role_value(key, role)

    def set_rows(self, rows: list[str]) -> None:
        if rows == self._rows:
            return
        self.beginResetModel()
        self._rows = rows
        self.endResetModel()

    def touch(self, keys) -> None:
        keys = set(keys)
        for i, k in enumerate(self._rows):
            if k in keys:
                idx = self.index(i)
                self.dataChanged.emit(idx, idx)

    def rows(self) -> list[str]:
        return self._rows


class ParamController(QObject):
    stateChanged = Signal()
    viewChanged = Signal()
    pendingChanged = Signal()
    writeChanged = Signal()
    rebootRecommendedChanged = Signal()

    def __init__(self, runtime) -> None:
        super().__init__()
        self._runtime = runtime
        self._mgr = getattr(runtime, "params", None)
        self._P = _backend_params() if self._mgr is not None else None
        self._model = ParamListModel(self)
        self._params: dict[str, dict] = {}
        self._version = -1
        self._state, self._message, self._received, self._total = "idle", "", 0, 0
        self._pending: dict[str, object] = {}
        self._errors: dict[str, str] = {}
        self._filter = ""
        self._group = ""
        self._component = -1             # -1 = all MAVLink components
        self._components: list[dict] = []
        self._modified_only = False
        self._groups: list[dict] = []
        self._writing = False
        self._write_done = 0
        self._write_total = 0
        self._write_ok = 0
        self._reboot_recommended = False
        self._results: list[tuple[str, dict]] = []
        self._results_lock = threading.Lock()
        self._timer = QTimer(self)
        self._timer.setInterval(150)
        self._timer.timeout.connect(self._poll)
        self._timer.start()

    # ---- model plumbing -------------------------------------------------------------

    def _resolve_key(self, name_or_key: str, comp_id: int | None = None) -> str | None:
        if name_or_key in self._params:
            return name_or_key
        if self._P is None:
            for k, p in self._params.items():
                if p.get("name", k) == name_or_key and (comp_id is None or int(p.get("comp", 1)) == comp_id):
                    return k
            return None
        parsed_cid, pname = self._P.split_param_key(name_or_key)
        cid = comp_id if comp_id is not None else parsed_cid
        if cid is not None:
            cand = self._P.param_key(cid, pname)
            return cand if cand in self._params else None
        # Bare name: prefer autopilot (comp 1 / target_component), else first match.
        dcomp = self._mgr._default_comp() if self._mgr is not None else 1
        cand = self._P.param_key(dcomp, pname)
        if cand in self._params:
            return cand
        for k, p in self._params.items():
            if p.get("name", k) == pname:
                return k
        return None

    def _role_value(self, key: str, role: int):
        p = self._params.get(key)
        M = ParamListModel
        if role == M.KeyRole:
            return key
        if p is None:
            return "" if role != M.CompRole else 0
        pname = p.get("name") or (self._P.split_param_key(key)[1] if self._P else key)
        comp = int(p.get("comp", 1))
        if role == M.NameRole:
            return pname
        if role == M.CompRole:
            return comp
        if role == M.CompLabelRole:
            return self._P.component_label(comp) if self._P else f"Comp {comp}"
        if role == M.ValueRole:
            return self._P.format_value(p["value"], p["type"])
        if role == M.TypeRole:
            return self._P.type_label(p["type"])
        if role == M.PendingRole:
            v = self._pending.get(key)
            return "" if v is None else self._P.format_value(v, p["type"])
        if role == M.ModifiedRole:
            return key in self._pending
        if role == M.ErrorRole:
            return self._errors.get(key, "")
        if role == M.IntegerRole:
            return self._P.is_integer_type(p["type"])
        ptype_lbl = self._P.type_label(p["type"])
        is_int = self._P.is_integer_type(p["type"])
        meta = _get_param_meta(pname, ptype_lbl, is_int)
        if role == M.SummaryRole:
            return str(meta.get("summary", ""))
        if role == M.ControlBadgeRole:
            ctrl = meta.get("control", "number")
            if ctrl == "bitmask":
                return "Bitmask"
            if ctrl == "enum":
                return f"Enum ({len(meta.get('options', []))})"
            if ctrl == "bool":
                return "Toggle"
            if "min" in meta and "max" in meta:
                return f"{meta['min']}–{meta['max']}"
            return str(meta.get("unit") or ptype_lbl)
        if role == M.DecodedValueRole:
            fmt = self._P.format_value(p["value"], p["type"])
            return _decode_meta_value(pname, p["value"], fmt, ptype_lbl, is_int)
        if role == M.DecodedPendingRole:
            v = self._pending.get(key)
            if v is None:
                return ""
            fmt = self._P.format_value(v, p["type"])
            return _decode_meta_value(pname, v, fmt, ptype_lbl, is_int)
        if role == M.UnitRole:
            return str(meta.get("unit", ""))
        if role == M.RebootRole:
            return bool(meta.get("reboot", False))
        return None

    def _rebuild_rows(self) -> None:
        f = self._filter.upper()
        items = []
        for key, p in self._params.items():
            comp = int(p.get("comp", 1))
            pname = str(p.get("name") or key)
            if self._component >= 0 and comp != self._component:
                continue
            if self._group and _group_of(pname) != self._group:
                continue
            if f:
                meta = _get_param_meta(pname)
                haystack = f"{pname} {meta.get('summary', '')} {meta.get('description', '')}".upper()
                if f not in haystack:
                    continue
            if self._modified_only and key not in self._pending:
                continue
            items.append((pname, comp, key))
        items.sort(key=lambda item: (item[0], item[1]))
        self._model.set_rows([item[2] for item in items])

    def _rebuild_groups(self) -> None:
        comp_counts: dict[int, int] = {}
        counts: dict[str, int] = {}
        for key, p in self._params.items():
            comp = int(p.get("comp", 1))
            pname = str(p.get("name") or key)
            comp_counts[comp] = comp_counts.get(comp, 0) + 1
            if self._component >= 0 and comp != self._component:
                continue
            g = _group_of(pname)
            counts[g] = counts.get(g, 0) + 1
        self._components = [
            {"id": cid, "label": self._P.component_label(cid) if self._P else f"Comp {cid}", "count": comp_counts[cid]}
            for cid in sorted(comp_counts)
        ]
        if self._component >= 0 and self._component not in comp_counts:
            self._component = -1
        self._groups = [
            {"name": g, "label": _group_display_label(g), "count": counts[g]}
            for g in sorted(counts)
        ]

    def _poll(self) -> None:
        self._apply_write_results()
        if self._mgr is None:
            return
        if self._mgr.version() == self._version:
            return
        snap = self._mgr.snapshot()
        self._version = snap["version"]
        new = snap["params"]
        names_changed = set(new) != set(self._params)
        changed = [k for k, p in new.items()
                   if k in self._params and self._params[k]["value"] != p["value"]]
        self._params = new
        if names_changed:
            dropped = [k for k in self._pending if k not in new]
            for k in dropped:
                self._pending.pop(k, None)
                self._errors.pop(k, None)
            if dropped:
                self.pendingChanged.emit()
            self._rebuild_groups()
            self._rebuild_rows()
            self.viewChanged.emit()
        elif changed:
            self._model.touch(changed)
        state = (snap["state"], snap["message"], snap["received"], snap["total"])
        if state != (self._state, self._message, self._received, self._total):
            self._state, self._message, self._received, self._total = state
            if self._state == "idle" and self._reboot_recommended:
                self._reboot_recommended = False
                self.rebootRecommendedChanged.emit()
            self.stateChanged.emit()

    # ---- properties ----------------------------------------------------------------

    @Property(QObject, constant=True)
    def model(self):
        return self._model

    @Property(bool, constant=True)
    def available(self) -> bool:
        return self._mgr is not None

    @Property(str, notify=stateChanged)
    def state(self) -> str:
        return self._state

    @Property(str, notify=stateChanged)
    def message(self) -> str:
        return self._message

    @Property(int, notify=stateChanged)
    def received(self) -> int:
        return self._received

    @Property(int, notify=stateChanged)
    def total(self) -> int:
        return self._total

    @Property(int, notify=viewChanged)
    def count(self) -> int:
        return len(self._params)

    @Property(int, notify=viewChanged)
    def shown(self) -> int:
        return len(self._model.rows())

    @Property("QVariantList", notify=viewChanged)
    def components(self) -> list:
        return list(self._components)

    @Property(int, notify=viewChanged)
    def component(self) -> int:
        return self._component

    @Property("QVariantList", notify=viewChanged)
    def groups(self) -> list:
        return list(self._groups)

    @Property(str, notify=viewChanged)
    def group(self) -> str:
        return self._group

    @Property(str, notify=viewChanged)
    def filter(self) -> str:
        return self._filter

    @Property(bool, notify=viewChanged)
    def modifiedOnly(self) -> bool:
        return self._modified_only

    @Property(int, notify=pendingChanged)
    def pendingCount(self) -> int:
        return len(self._pending)

    @Property(int, notify=pendingChanged)
    def errorCount(self) -> int:
        return len(self._errors)

    @Property(bool, notify=writeChanged)
    def writing(self) -> bool:
        return self._writing

    @Property(int, notify=writeChanged)
    def writeDone(self) -> int:
        return self._write_done

    @Property(int, notify=writeChanged)
    def writeTotal(self) -> int:
        return self._write_total

    @Property(int, notify=writeChanged)
    def writeOk(self) -> int:
        return self._write_ok

    @Property(bool, notify=rebootRecommendedChanged)
    def rebootRecommended(self) -> bool:
        return self._reboot_recommended

    # ---- view slots ----------------------------------------------------------------

    @Slot(str)
    def setFilter(self, text: str) -> None:
        self._filter = (text or "").strip()
        self._rebuild_rows()
        self.viewChanged.emit()

    @Slot(int)
    def setComponent(self, comp_id: int) -> None:
        cid = int(comp_id)
        self._component = -1 if cid == self._component else cid
        self._group = ""
        self._rebuild_groups()
        self._rebuild_rows()
        self.viewChanged.emit()

    @Slot(str)
    def setGroup(self, group: str) -> None:
        self._group = "" if group == self._group else (group or "")
        self._rebuild_rows()
        self.viewChanged.emit()

    @Slot(bool)
    def setModifiedOnly(self, on: bool) -> None:
        self._modified_only = bool(on)
        self._rebuild_rows()
        self.viewChanged.emit()

    @Slot(str, result="QVariantMap")
    def describeParam(self, key: str) -> dict:
        """Return rich human-readable metadata, options, bitmasks & current/staged values."""
        rkey = self._resolve_key(key)
        p = self._params.get(rkey) if rkey is not None else None
        if p is None:
            return {"found": False}
        pname = str(p.get("name") or rkey)
        ptype_lbl = self._P.type_label(p["type"]) if self._P else "FLOAT"
        is_int = self._P.is_integer_type(p["type"]) if self._P else False
        meta = _get_param_meta(pname, ptype_lbl, is_int)
        fmt_val = self._P.format_value(p["value"], p["type"]) if self._P else str(p["value"])
        has_pending = rkey in self._pending
        raw_target = self._pending[rkey] if has_pending else p["value"]
        fmt_target = self._P.format_value(raw_target, p["type"]) if self._P else str(raw_target)
        return {
            "found": True,
            "key": rkey,
            "name": pname,
            "comp": int(p.get("comp", 1)),
            "ptype": ptype_lbl,
            "integer": is_int,
            "value": fmt_val,
            "rawValue": float(p["value"]),
            "modified": has_pending,
            "pending": fmt_target if has_pending else "",
            "activeNum": float(raw_target),
            "decodedValue": _decode_meta_value(pname, p["value"], fmt_val, ptype_lbl, is_int),
            "decodedTarget": _decode_meta_value(pname, raw_target, fmt_target, ptype_lbl, is_int),
            "error": self._errors.get(rkey, ""),
            "summary": meta.get("summary", ""),
            "description": meta.get("description", ""),
            "control": meta.get("control", "number"),
            "unit": meta.get("unit", ""),
            "min": meta.get("min", None),
            "max": meta.get("max", None),
            "step": meta.get("step", 1 if is_int else 0.1),
            "default": meta.get("default", None),
            "reboot": bool(meta.get("reboot", False)),
            "options": list(meta.get("options", [])),
            "bits": list(meta.get("bits", [])),
        }

    # ---- loading -------------------------------------------------------------------

    @Slot()
    def refresh(self) -> None:
        if self._mgr is None or self._writing:
            return
        if self._reboot_recommended:
            self._reboot_recommended = False
            self.rebootRecommendedChanged.emit()
        self._mgr.request_all()
        self._poll()

    @Slot()
    def retryMissing(self) -> None:
        if self._mgr is None or self._writing:
            return
        self._mgr.request_missing()
        self._poll()

    @Slot()
    def ensureLoaded(self) -> None:
        """Window opened: download once if idle/error, or resume if partial."""
        if self._mgr is None:
            return
        if self._state in ("idle", "error"):
            self.refresh()
        elif self._state == "partial":
            self.retryMissing()

    @Slot(str)
    def refreshOne(self, name_or_key: str) -> None:
        if self._mgr is not None:
            key = self._resolve_key(name_or_key) or name_or_key
            self._mgr.refresh(key)

    # ---- staging -------------------------------------------------------------------

    def _parse(self, key: str, text: str):
        p = self._params.get(key)
        if p is None:
            raise ValueError("Unknown parameter")
        t = (text or "").strip()
        if not t:
            raise ValueError("Enter a value")
        if self._P.is_integer_type(p["type"]):
            try:
                value = int(t, 0)               # accepts 0x.. for bitmasks
            except ValueError:
                f = float(t)
                if f != int(f):
                    raise ValueError("This parameter takes a whole number")
                value = int(f)
        else:
            value = float(t)
        self._P.encode_value(value, p["type"], False)   # range / finite check
        return value

    @Slot(str, str, result="QVariantMap")
    def stage(self, name_or_key: str, text: str) -> dict:
        key = self._resolve_key(name_or_key)
        p = self._params.get(key) if key is not None else None
        if key is None or p is None:
            return {"ok": False, "error": "Unknown parameter"}
        try:
            value = self._parse(key, text)
        except (TypeError, ValueError) as exc:
            msg = str(exc)
            if msg.startswith(("could not convert", "invalid literal")):
                msg = "Not a number"
            return {"ok": False, "error": msg}
        if self._P.values_equal(value, p["value"], p["type"]):
            self.unstage(key)
            return {"ok": True, "error": ""}
        self._pending[key] = value
        self._errors.pop(key, None)
        self._model.touch([key])
        self.pendingChanged.emit()
        return {"ok": True, "error": ""}

    @Slot(str)
    def unstage(self, name_or_key: str) -> None:
        key = name_or_key if name_or_key in self._pending else (self._resolve_key(name_or_key) or name_or_key)
        had = self._pending.pop(key, None) is not None
        self._errors.pop(key, None)
        if had:
            self._model.touch([key])
            if self._modified_only:
                self._rebuild_rows()
                self.viewChanged.emit()
            self.pendingChanged.emit()

    @Slot()
    def discardAll(self) -> None:
        if self._writing:
            return
        names = list(self._pending)
        self._pending.clear()
        self._errors.clear()
        self._model.touch(names)
        if self._modified_only:
            self._rebuild_rows()
            self.viewChanged.emit()
        self.pendingChanged.emit()

    # ---- writing -------------------------------------------------------------------

    @Slot()
    def writeAll(self) -> None:
        if self._mgr is None or self._writing or not self._pending:
            return
        jobs = sorted(self._pending.items())
        self._writing, self._write_done, self._write_total, self._write_ok = True, 0, len(jobs), 0
        self.writeChanged.emit()

        def run() -> None:
            for name, value in jobs:
                res = self._mgr.set_param(name, value)
                with self._results_lock:
                    self._results.append((name, res))
                if res.get("error", "").startswith("Vehicle is armed") or res.get("error") == "No vehicle link":
                    # Same answer for every remaining edit: stop, keep them staged.
                    with self._results_lock:
                        self._results.append(("__stop__", res))
                    break
            with self._results_lock:
                self._results.append(("__done__", {}))

        threading.Thread(target=run, daemon=True, name="param-write").start()

    def _apply_write_results(self) -> None:
        with self._results_lock:
            results, self._results = self._results, []
        if not results:
            return
        touched = []
        for name, res in results:
            if name == "__done__":
                self._writing = False
                continue
            if name == "__stop__":
                for n in self._pending:
                    if n not in self._errors:
                        self._errors[n] = res.get("error", "Stopped")
                        touched.append(n)
                continue
            self._write_done += 1
            if res.get("ok"):
                self._write_ok += 1
                p = self._params.get(name)
                if p is not None and self._P is not None:
                    pname = str(p.get("name") or name)
                    ptype_lbl = self._P.type_label(p["type"])
                    is_int = self._P.is_integer_type(p["type"])
                    if _get_param_meta(pname, ptype_lbl, is_int).get("reboot"):
                        self._reboot_recommended = True
                self._pending.pop(name, None)
                self._errors.pop(name, None)
            else:
                self._errors[name] = res.get("error", "Failed")
            touched.append(name)
        self._model.touch(touched)
        if self._modified_only:
            self._rebuild_rows()
            self.viewChanged.emit()
        self.pendingChanged.emit()
        self.writeChanged.emit()
        if self._reboot_recommended:
            self.rebootRecommendedChanged.emit()

    # ---- files -----------------------------------------------------------------------

    @Slot(str, result="QVariantMap")
    def exportTo(self, url: str) -> dict:
        if not self._params:
            return {"ok": False, "error": "Nothing to export — load parameters first"}
        path = _local_path(url)
        if path.suffix == "":
            path = path.with_suffix(".params")
        if path.is_symlink():
            return {"ok": False, "error": "Refusing to overwrite a symlink"}
        m = self._mgr._master() if self._mgr is not None else None
        sysid = int(getattr(m, "target_system", 1) or 1) if m else 1
        compid = int(getattr(m, "target_component", 1) or 1) if m else 1
        try:
            path.write_text(self._P.export_text(self._params, sysid, compid))
        except OSError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "error": "", "path": str(path), "count": len(self._params)}

    @Slot(str, result="QVariantMap")
    def importFrom(self, url: str) -> dict:
        if not self._params:
            return {"ok": False, "error": "Load the vehicle's parameters first"}
        path = _local_path(url)
        try:
            if not path.is_file():
                return {"ok": False, "error": "Not a regular file"}
            if path.stat().st_size > 4 * 1024 * 1024:
                return {"ok": False, "error": "Parameter file too large (max 4 MB)"}
            entries = self._P.parse_text_entries(path.read_text(encoding="utf-8", errors="replace"))
        except OSError as exc:
            return {"ok": False, "error": str(exc)}
        if not entries:
            return {"ok": False, "error": "No parameters found in that file"}
        staged = unknown = same = bad = 0
        for comp_id, name, value in entries:
            key = self._resolve_key(name, comp_id)
            p = self._params.get(key) if key is not None else None
            if key is None or p is None:
                unknown += 1
                continue
            res = self.stage(key, repr(int(value)) if self._P.is_integer_type(p["type"]) and value == int(value) else repr(value))
            if not res["ok"]:
                bad += 1
            elif key in self._pending:
                staged += 1
            else:
                same += 1
        return {"ok": True, "error": "", "staged": staged, "unchanged": same,
                "unknown": unknown, "invalid": bad}
