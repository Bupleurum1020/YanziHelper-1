from __future__ import annotations

# YH-ORIGIN: Yukki / ssyb | CFG-01 | publication trace; see NOTICE.md.
import configparser
import math
from pathlib import Path


KEY_OPTIONS = ["", *list("abcdefghijklmnopqrstuvwxyz"), *list("1234567890"),
               *(f"f{i}" for i in range(1, 13)), *(f"num{i}" for i in range(10)), "tab", "space"]
MOUSE_KEY_LABELS = {
    "x1": "侧键 X1", "x2": "侧键 X2",
    "wheel_up": "滚轮向上", "wheel_down": "滚轮向下",
}
_MOUSE_KEYS_BY_LABEL = {label.lower(): key for key, label in MOUSE_KEY_LABELS.items()}
SKILLS = (("上元点鬟", "sy"), ("翔鸾舞柳", "xl"), ("回雪飘摇", "hx"),
          ("风袖低昂", "fx"), ("王母挥袂", "wm"), ("婆罗门", "bl"))
TARGET_MODES = {"none": "助手不选人", "lowest": "选血低", "ally": "选盟友"}
YUN_FLOW_IDS = ("whack", "hot", "manual")
YUN_FLOW_LABELS = dict(zip(YUN_FLOW_IDS, ("打地鼠", "铺 HoT", "手动目标")))
YUN_FLOW_PRESETS = {"whack": ("lowest", "lowest"), "hot": ("ally", "none"),
                    "manual": ("none", "none")}
YUN_FLOW_DEFAULTS = {f"yun_{flow}_enabled": str(int(flow == "manual")) for flow in YUN_FLOW_IDS}
YUN_FLOW_DEFAULTS.update({f"yun_{flow}_{slot}": mode for flow in YUN_FLOW_IDS[:2]
                          for slot, mode in zip(("before", "after"), YUN_FLOW_PRESETS[flow])})
DEFAULTS = {
    "wanqing": "0",
    "overlay_opacity": "100", "overlay_position": "", "overlay_toggle": "",
    "toggle": "f3", "delay_ms": "40", "loop_interval_s": "1.2",
    "hx1": "q", "hx2": "f11", "sy1": "e", "sy2": "f10",
    "xl1": "3", "xl2": "f9", "wm1": "r", "wm2": "f8",
    "fx1": "2", "fx2": "f7", "bl1": "", "bl2": "",
    "sy_low": "", "xl_low": "", "target_mode": "none", "advanced_open": "0",
    "target_low_key": "", "target_ally_key": "", "target_delay_ms": "40",
    "target_before": "", "target_after": "", "ally_hx_low": "0", "foreground_guard": "0",
}
KEY_FIELDS = ("toggle", "overlay_toggle", *(f"{prefix}{n}" for _, prefix in SKILLS for n in (1, 2)),
              "sy_low", "xl_low", "target_low_key", "target_ally_key")
TRIGGER_LABELS = {"overlay_toggle": "切换助手流程／选人", "toggle": "总开关", "sy1": "上元普通键", "xl1": "翔舞普通键",
                  "sy_low": "上元最低血量键", "xl_low": "翔舞最低血量键",
                  "wm1": "王母普通键", "fx1": "风袖普通键", "bl1": "婆罗门普通键"}
MOUSE_TRIGGER_FIELDS = frozenset((*TRIGGER_LABELS, "ft_toggle", "ft_begin", "ft_confirm", "ft_cw_begin"))

FEITIAN_GROUPS = (
    (("ft_toggle", "刷血总开关", "f3"), ("ft_begin", "非橙武爆发", "f4"),
     ("ft_confirm", "通用确认／恢复", "f5")),
    (("ft_pet", "蝶鸾（宠物栏）", "f10"), ("ft_heal", "醉舞九天", "f11"),
     ("ft_target_key", "选择最低血量队友", "f12")),
    (("ft_self", "选择自己", "f1"), ("ft_snake", "灵蛇引", "1"), ("ft_scorpion", "圣蝎引", "2")),
    (("ft_sacrifice", "蛊虫献祭", "3"), ("ft_nuwa", "女娲补天", "4"), ("ft_butterfly", "碧蝶引", "5")),
)
DEFAULTS.update({key: default for group in FEITIAN_GROUPS for key, _, default in group})
DEFAULTS.update(school="yunchang", ft_loop_ms="100", ft_burst_ms="1500", ft_plant="")
DEFAULTS.update(ft_use_macro="0", ft_macro_key="")
CW_FIELDS = (("ft_cw_begin", "橙武爆发触发键"), ("ft_weapon", "游戏：橙武特效"),
             ("ft_shengshou", "游戏：圣手织天"))
DEFAULTS.update(dict.fromkeys((key for key, _ in CW_FIELDS), ""))


def feitian_steps(cfg, group):
    delay = float(cfg["ft_loop_ms" if group == 1 else "ft_burst_ms"]) / 1000
    return tuple((cfg[key], delay if i else 0.0)
                 for i, (key, _, _) in enumerate(FEITIAN_GROUPS[group]))


def cw_finisher(cfg):
    gap = float(cfg["ft_loop_ms"]) / 1000
    steps = [(cfg["ft_weapon"], 0), (cfg["ft_target_key"], gap)]
    for index in range(4):
        steps.append((cfg["ft_shengshou"], gap if index == 0 else max(gap, 2 - 3 * gap)))
        steps.extend((cfg[key], gap) for key in ("ft_pet", "ft_heal", "ft_target_key"))
    return tuple(steps)


def normalize_key(key: str) -> str:
    key = (key or "").strip().lower()
    return _MOUSE_KEYS_BY_LABEL.get(key, key)


def key_options(field: str) -> tuple[str, ...]:
    return (*KEY_OPTIONS, *MOUSE_KEY_LABELS) if field in MOUSE_TRIGGER_FIELDS else tuple(KEY_OPTIONS)


def key_label(key: str) -> str:
    key = normalize_key(key)
    return MOUSE_KEY_LABELS.get(key, key.upper())


def read_config_file(path: Path) -> dict[str, str]:
    parser = configparser.ConfigParser(interpolation=None)
    if not path.exists():
        return {}
    with path.open(encoding="utf-8-sig") as stream:
        parser.read_file(stream)
    if not parser.has_section("SETTINGS"):
        return {}
    settings = parser["SETTINGS"]
    data = {k: v for k, v in settings.items() if k in DEFAULTS or k in YUN_FLOW_DEFAULTS}
    # Migrate the old ordinary lowest-health mode to explicit target slots.
    if (settings.get("low_timing") == "before_hx" and data.get("target_mode") == "lowest"
            and not (data.get("target_before") or data.get("target_after"))):
        data.update(target_before="none", target_after="lowest")
    return data


def write_config_file(path: Path, data: dict[str, str], *, preserve: bool = False) -> None:
    parser = configparser.ConfigParser(interpolation=None)
    if preserve and path.exists():
        with path.open(encoding="utf-8-sig") as stream:
            parser.read_file(stream)
    if not parser.has_section("SETTINGS"):
        parser.add_section("SETTINGS")
    parser.remove_option("SETTINGS", "low_timing")
    parser["SETTINGS"].update({k: data.get(k, default) for k, default in DEFAULTS.items()})
    parser["SETTINGS"].update(yun_flow_settings(data))
    _write_ini(path, parser)


def exit_reminder_disabled(path: Path) -> bool:
    try:
        preferences = _read_preferences(path)
        return preferences.get("PREFERENCES", "skip_dd_exit_reminder", fallback="0") == "1"
    except (OSError, configparser.Error, UnicodeError):
        return False


def disable_exit_reminder(path: Path) -> None:
    preferences = _read_preferences(path)
    if not preferences.has_section("PREFERENCES"):
        preferences.add_section("PREFERENCES")
    preferences.set("PREFERENCES", "skip_dd_exit_reminder", "1")
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_ini(path, preferences)


def _read_preferences(path: Path) -> configparser.ConfigParser:
    preferences = configparser.ConfigParser(interpolation=None)
    try:
        with path.open(encoding="utf-8-sig") as stream:
            preferences.read_file(stream)
    except FileNotFoundError:
        pass
    return preferences


def _write_ini(path: Path, parser: configparser.ConfigParser) -> None:
    # Replace only after the complete file has been written successfully.
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        parser.write(stream)
    temporary.replace(path)


def target_slots(cfg, dedicated=False):
    if dedicated:
        return "lowest", "none"
    if cfg.get("target_before") or cfg.get("target_after"):
        return cfg.get("target_before", ""), cfg.get("target_after", "")
    # Profiles saved before independent slots used a mode, timing and checkbox.
    mode = cfg.get("target_mode", DEFAULTS["target_mode"])
    if mode == "lowest":
        return "lowest", "none"
    return mode, "lowest" if mode == "ally" and cfg.get("ally_hx_low") == "1" else "none"


def yun_flow_settings(cfg):
    """Read explicit profiles or keep the old automatic/manual pair on upgrade."""
    if any(field in cfg for field in YUN_FLOW_DEFAULTS):
        return {field: cfg.get(field, default) for field, default in YUN_FLOW_DEFAULTS.items()}
    before, after = target_slots(cfg)
    automatic = "hot" if "ally" in (before, after) else "whack"
    return {**YUN_FLOW_DEFAULTS, f"yun_{automatic}_enabled": "1",
            f"yun_{automatic}_before": before, f"yun_{automatic}_after": after}


def enabled_yun_flows(cfg):
    settings = yun_flow_settings(cfg)
    return tuple(flow for flow in YUN_FLOW_IDS if settings[f"yun_{flow}_enabled"] == "1")


def next_yun_flow(enabled, current):
    start = YUN_FLOW_IDS.index(current) + 1 if current in YUN_FLOW_IDS else 0
    return next((flow for flow in YUN_FLOW_IDS[start:] + YUN_FLOW_IDS[:start] if flow in enabled), None)


def yun_target_slots(cfg, flow_id, dedicated=False):
    if flow_id == "manual":
        return YUN_FLOW_PRESETS[flow_id]
    if dedicated:
        return "lowest", "none"
    settings = yun_flow_settings(cfg)
    return tuple(settings[f"yun_{flow_id}_{position}"] for position in ("before", "after"))


def yun_target_keys(cfg, flow_id, trigger):
    selectors = {"lowest": cfg["target_low_key"], "ally": cfg["target_ally_key"], "none": ""}
    dedicated = bool(trigger and trigger in (cfg.get("sy_low"), cfg.get("xl_low")))
    return tuple(selectors[slot] for slot in yun_target_slots(cfg, flow_id, dedicated))


def validate_config(data: dict[str, str]) -> dict[str, str]:
    cfg = {**DEFAULTS, **data, **yun_flow_settings(data)}
    if cfg["school"] not in {"yunchang", "feitian"}:
        raise ValueError("请选择有效的流派。")
    used_feitian = {}
    if cfg["ft_use_macro"] not in {"0", "1"}:
        raise ValueError("请选择有效的爆发模式。")
    macro_mode = cfg["ft_use_macro"] == "1"
    for group in FEITIAN_GROUPS:
        for field, label, _ in group:
            key = cfg[field] = normalize_key(cfg[field])
            if key not in key_options(field):
                raise ValueError(f"请选择有效的飞天承华{label}按键。")
            if macro_mode and group in FEITIAN_GROUPS[2:] and field != "ft_self":
                continue
            if not key:
                raise ValueError(f"请设置飞天承华的{label}按键。")
            if key in used_feitian:
                raise ValueError(f"飞天承华：{label}与{used_feitian[key]}不能使用同一个按键。")
            used_feitian[key] = label
    optional = (("ft_plant", "迷仙引梦"), *CW_FIELDS, ("overlay_toggle", TRIGGER_LABELS["overlay_toggle"]))
    cfg["ft_macro_key"] = normalize_key(cfg["ft_macro_key"])
    if cfg["ft_macro_key"] not in KEY_OPTIONS:
        raise ValueError("请选择有效的游戏内爆发宏快捷键。")
    if macro_mode:
        if not cfg["ft_macro_key"]:
            raise ValueError("请设置游戏内爆发宏快捷键。")
        optional += (("ft_macro_key", "游戏内爆发宏"),)
    for field, label in optional:
        key = cfg[field] = normalize_key(cfg[field])
        if key not in key_options(field):
            raise ValueError(f"请选择有效的{label}快捷键。")
        if key in used_feitian:
            raise ValueError(f"{label}与{used_feitian[key]}不能使用同一个按键。")
        if key:
            used_feitian[key] = label
    if cfg["ft_cw_begin"] and not (cfg["ft_weapon"] and cfg["ft_shengshou"]):
        raise ValueError("设置橙武爆发触发键后，请同时绑定橙武特效和圣手织天。")
    for field in KEY_FIELDS:
        cfg[field] = normalize_key(cfg[field])
        if cfg[field] not in key_options(field):
            raise ValueError(f"不支持的按键：{key_label(cfg[field])}")
    if not cfg["toggle"]:
        raise ValueError("请设置总开关键。")
    for field, label, minimum, maximum in (("ft_loop_ms", "刷血按键间隔(ms)", 10, 60000),
                                           ("ft_burst_ms", "爆发按键间隔(ms)", 10, 60000),
                                           ("delay_ms", "接回雪延迟(ms)", 0, 60000),
                                           ("target_delay_ms", "选人后等待(ms)", 0, 60000),
                                           ("loop_interval_s", "二段回雪时间(s)", 0.05, 3600)):
        try:
            value = float(cfg[field])
        except (ValueError, TypeError):
            raise ValueError(f"{label}必须填写数字。") from None
        if not math.isfinite(value) or not minimum <= value <= maximum:
            raise ValueError(f"{label}必须是 {minimum:g} 至 {maximum:g} 之间的有限数字。")
    if cfg["target_mode"] not in TARGET_MODES:
        raise ValueError("请选择有效的选人模式。")
    if cfg["advanced_open"] not in {"0", "1"}:
        raise ValueError("高级设置页面配置无效。")
    if cfg["ally_hx_low"] not in {"0", "1"}:
        raise ValueError("回雪前选最低血量的配置无效。")
    if cfg["wanqing"] not in {"0", "1"}:
        raise ValueError("适配晚晴的配置无效。")
    if cfg["foreground_guard"] not in {"0", "1"}:
        raise ValueError("前台窗口保护的配置无效。")

    used: dict[str, str] = {}
    for field, label in TRIGGER_LABELS.items():
        key = cfg[field]
        if not key:
            continue
        if key in used:
            raise ValueError(f"{label}与{used[key]}不能使用同一个按键（{key_label(key)}）。")
        used[key] = label
    if cfg["hx1"] and cfg["hx1"] in used:
        raise ValueError(f"{used[cfg['hx1']]}不能占用回雪普通键（{cfg['hx1'].upper()}）。")
    # DD output is not guaranteed to carry the Windows injected flag. Keep its
    # keys separate from physical triggers instead of ignoring real input for 250ms.
    outputs = {cfg[field] for field in (*(f"{p}2" for _, p in SKILLS), "target_low_key", "target_ally_key")}
    for key in outputs - {""}:
        if key in used:
            raise ValueError(f"游戏技能／选人快捷键 {key.upper()} 与{used[key]}冲突，请使用不同按键。")
    # A game key cannot cast two different skills. Include direct HX's primary
    # binding as well as all second bindings; two bindings of HX itself may match.
    game_keys: dict[str, tuple[str, str]] = {}
    for name, prefix in SKILLS:
        fields = (f"{prefix}1", f"{prefix}2") if prefix == "hx" else (f"{prefix}2",)
        for field in fields:
            key = cfg[field]
            if not key:
                continue
            if key in game_keys and game_keys[key][0] != prefix:
                raise ValueError(f"{name}与{game_keys[key][1]}不能使用同一个游戏快捷键（{key.upper()}）。")
            game_keys[key] = (prefix, name)
    if cfg["target_low_key"] and cfg["target_low_key"] == cfg["target_ally_key"]:
        raise ValueError("最低血量与选择盟友需要设置不同的游戏快捷键。")
    for target in ("target_low_key", "target_ally_key"):
        if cfg[target] and cfg[target] in {cfg[f"{p}{n}"] for _, p in SKILLS for n in (1, 2)}:
            raise ValueError("游戏选人快捷键不能与游戏技能键相同。")
    for label, prefix in SKILLS:
        if prefix == "hx":
            continue
        if cfg[f"{prefix}1"] or cfg.get(f"{prefix}_low"):
            if not cfg[f"{prefix}2"] or not cfg["hx2"]:
                raise ValueError(f"设置{label}触发键后，请同时设置该技能和回雪的游戏第二快捷键。")
    uses_ordinary_trigger = any(cfg[f"{prefix}1"] for _, prefix in SKILLS if prefix != "hx")
    if any(cfg[f"yun_{flow}_enabled"] not in {"0", "1"} for flow in YUN_FLOW_IDS):
        raise ValueError("云裳流程的启用设置无效。")
    enabled = enabled_yun_flows(cfg)
    if not enabled:
        raise ValueError("请至少启用一个云裳流程。")
    for flow in YUN_FLOW_IDS[:2]:
        if any(slot not in TARGET_MODES for slot in yun_target_slots(cfg, flow)):
            raise ValueError(f"请分别设置{YUN_FLOW_LABELS[flow]}的技能前和回雪前选人模式。")
    if cfg["school"] == "yunchang":
        modes = {mode for flow in enabled for mode in yun_target_slots(cfg, flow)} if uses_ordinary_trigger else set()
        automatic_enabled = any(flow != "manual" for flow in enabled)
        low_needed = "lowest" in modes or (automatic_enabled and (cfg["sy_low"] or cfg["xl_low"]))
        if low_needed and not cfg["target_low_key"]:
            raise ValueError("请填写游戏中“选择最低血量”的快捷键。")
        if "ally" in modes and not cfg["target_ally_key"]:
            raise ValueError("请填写游戏中“选择盟友”的快捷键。")
    return cfg


def hotkey_sets(cfg: dict[str, str]) -> tuple[set[str], set[str]]:
    suppressed = {cfg[k] for k in ("sy1", "xl1", "sy_low", "xl_low", "wm1", "fx1", "bl1") if cfg[k]}
    return suppressed, set()


def action_for(cfg: dict[str, str], trigger: str, *, flow_id: str | None = None):
    # Yukki / ssyb [CFG-02]: keep target selection and skill order in one plan.
    """Return immutable key/delay steps, repeat flag and repeat interval."""
    if flow_id is None:
        flow_id = next(iter(enabled_yun_flows(cfg)), None)
        if flow_id is None:
            return None
    delay = float(cfg["delay_ms"]) / 1000.0
    select_delay = float(cfg["target_delay_ms"]) / 1000.0
    for _, prefix in SKILLS:
        if prefix == "hx":
            continue
        ordinary, lowest = cfg[f"{prefix}1"], cfg.get(f"{prefix}_low")
        if trigger and trigger in {ordinary, lowest}:
            before_key, after_key = yun_target_keys(cfg, flow_id, trigger)
            steps = []
            if before_key:
                steps.append((before_key, 0.0))
            steps.append((cfg[f"{prefix}2"], select_delay if before_key else 0.0))
            if after_key:
                steps.append((after_key, delay))
            steps.append((cfg["hx2"], select_delay if after_key else delay))
            return tuple(steps), prefix in ("sy", "xl"), float(cfg["loop_interval_s"])
    return None
