"""Anki's deck options and study preferences: one table for reading, validation and documentation.

Ranges and choices come from Anki 26.9.5: the narrower of what the deck options screen offers and what
the backend accepts (it silently replaces anything else with the default, so it must never see it).
Standard library only; Anki itself is imported when a setting is written.

`python study_settings.py` prints the tables for README.md.
"""

from __future__ import annotations

import datetime as dt
import math
import re
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Tuple

PRESET, DECK, COLLECTION = "preset", "this deck", "whole collection"
MAX_STEP_MINUTES = 36500 * 1440  # Anki's longest interval; more seconds would not fit Anki's field

MIX = {"mixed": 0, "after_reviews": 1, "before_reviews": 2}
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
DAY_LOAD = {"minimum": 0.0, "reduced": 0.5, "normal": 1.0}
EASES = {"again": 1, "hard": 2, "good": 3, "easy": 4}


class Setting(NamedTuple):
    key: str
    group: str
    field: str   # name in Anki's own data
    kind: str    # int, float, bool, choice, steps, params, date, search, easy_days, answer_keys, code
    help: str
    lo: float = 0
    hi: float = 0
    choices: Dict[str, int] = {}
    scope: str = PRESET
    confirm: str = ""      # what happens to existing cards, if that needs confirm: true
    nullable: bool = False
    # Preferences only: which part of Anki's preferences; a factor from Anki's unit; inverted booleans
    section: str = ""
    factor: int = 1
    inverted: bool = False
    readonly: bool = False


FSRS = Setting(
    "fsrs", "FSRS", "fsrs", "bool", "use the FSRS scheduler instead of SM-2", scope=COLLECTION,
    confirm="switches the scheduler of the whole collection and recalculates the memory state of all cards; "
            "all future intervals change (due dates stay, unless reschedule_cards_on_change is set too)")

DECK_OPTIONS: Tuple[Setting, ...] = (
    Setting("new_cards_per_day", "Daily limits", "new_per_day", "int", "new cards per day", 0, 9999),
    Setting("maximum_reviews_per_day", "Daily limits", "reviews_per_day", "int", "maximum reviews per day", 0, 9999),
    Setting("new_cards_per_day_this_deck", "Daily limits", "new", "int",
            "new cards per day for this deck only, instead of the preset's limit", 0, 9999, scope=DECK, nullable=True),
    Setting("maximum_reviews_per_day_this_deck", "Daily limits", "review", "int",
            "maximum reviews per day for this deck only, instead of the preset's limit", 0, 9999, scope=DECK,
            nullable=True),
    Setting("new_cards_today_only", "Daily limits", "new_today", "int", "new card limit of this deck for today only",
            0, 9999, scope=DECK, nullable=True),
    Setting("maximum_reviews_today_only", "Daily limits", "review_today", "int",
            "review limit of this deck for today only", 0, 9999, scope=DECK, nullable=True),
    Setting("new_cards_ignore_review_limit", "Daily limits", "new_cards_ignore_review_limit", "bool",
            "show new cards even when the review limit is reached", scope=COLLECTION),
    Setting("limits_start_from_top", "Daily limits", "apply_all_parent_limits", "bool",
            "also apply the limits of parent decks when studying a subdeck", scope=COLLECTION),

    Setting("learning_steps", "New cards", "learn_steps", "steps", "learning steps, e.g. ['1m', '10m', '1d']"),
    Setting("graduating_interval_days", "New cards", "graduating_interval_good", "int",
            "interval after the last learning step (Good)", 1, 9999),
    Setting("easy_interval_days", "New cards", "graduating_interval_easy", "int",
            "interval when pressing Easy on a new card; not below graduating_interval_days", 1, 9999),
    Setting("new_card_insertion_order", "New cards", "new_card_insert_order", "choice",
            "position given to new cards", choices={"sequential": 0, "random": 1},
            confirm="reorders all existing new cards of the preset"),

    Setting("relearning_steps", "Lapses", "relearn_steps", "steps", "relearning steps after a lapse, e.g. ['10m']"),
    Setting("minimum_interval_days", "Lapses", "minimum_lapse_interval", "int", "shortest interval after a lapse",
            1, 9999),
    Setting("leech_threshold", "Lapses", "leech_threshold", "int", "lapses before a card is a leech", 1, 9999),
    Setting("leech_action", "Lapses", "leech_action", "choice", "what happens to a leech",
            choices={"suspend": 0, "tag_only": 1}),

    Setting("new_card_gather_order", "Display order", "new_card_gather_priority", "choice",
            "which new cards are picked first",
            choices={"deck": 0, "deck_then_random_notes": 5, "ascending_position": 1, "descending_position": 2,
                     "random_notes": 3, "random_cards": 4}),
    Setting("new_card_sort_order", "Display order", "new_card_sort_order", "choice",
            "how the picked new cards are sorted; some choices do not fit a random gather order",
            choices={"card_type": 0, "order_gathered": 1, "card_type_then_random": 2,
                     "random_note_then_card_type": 3, "random": 4}),
    Setting("new_cards_order", "Display order", "new_mix", "choice", "new cards relative to reviews", choices=MIX),
    Setting("interday_learning_order", "Display order", "interday_learning_mix", "choice",
            "learning cards with steps of a day or more relative to reviews", choices=MIX),
    Setting("review_sort_order", "Display order", "review_order", "choice",
            "order of reviews (ease means difficulty with FSRS, where low ease is high difficulty; "
            "retrievability needs FSRS)",
            choices={"due_date": 0, "due_date_then_deck": 1, "deck_then_due_date": 2, "ascending_intervals": 3,
                     "descending_intervals": 4, "ascending_ease": 5, "descending_ease": 6,
                     "ascending_retrievability": 7, "descending_retrievability": 11, "relative_overdueness": 12,
                     "random": 8, "order_added": 9, "reverse_order_added": 10}),

    Setting("bury_new_siblings", "Burying", "bury_new", "bool", "bury new siblings until the next day"),
    Setting("bury_review_siblings", "Burying", "bury_reviews", "bool", "bury review siblings until the next day"),
    Setting("bury_interday_learning_siblings", "Burying", "bury_interday_learning", "bool",
            "bury interday learning siblings"),

    Setting("maximum_answer_seconds", "Timer", "cap_answer_time_to_secs", "int",
            "longest answer time that is recorded per review", 1, 7200),
    Setting("show_answer_timer", "Timer", "show_timer", "bool", "show a timer during review"),
    Setting("stop_timer_on_answer", "Timer", "stop_timer_on_answer", "bool",
            "stop the timer on screen when the answer is shown"),

    Setting("seconds_to_show_question", "Auto advance", "seconds_to_show_question", "float",
            "auto advance: seconds on the question (0 = off)", 0, 9999),
    Setting("seconds_to_show_answer", "Auto advance", "seconds_to_show_answer", "float",
            "auto advance: seconds on the answer (0 = off)", 0, 9999),
    Setting("wait_for_audio", "Auto advance", "wait_for_audio", "bool", "auto advance: wait until audio has finished"),
    Setting("question_action", "Auto advance", "question_action", "choice", "auto advance: after the question time",
            choices={"show_answer": 0, "show_reminder": 1}),
    Setting("answer_action", "Auto advance", "answer_action", "choice", "auto advance: after the answer time",
            choices={"bury_card": 0, "answer_again": 1, "answer_good": 2, "answer_hard": 3, "show_reminder": 4}),

    Setting("disable_autoplay", "Audio", "disable_autoplay", "bool", "do not play audio automatically"),
    Setting("skip_question_when_replaying_answer", "Audio", "skip_question_when_replaying_answer", "bool",
            "replaying on the answer side plays only the answer's audio"),

    FSRS,
    Setting("desired_retention", "FSRS", "desired_retention", "float", "FSRS target recall probability", 0.7, 0.99),
    Setting("desired_retention_this_deck", "FSRS", "desired_retention", "float",
            "FSRS target recall probability for this deck only, instead of the preset's", 0.7, 0.99, scope=DECK,
            nullable=True),
    Setting("fsrs_parameters", "FSRS", "fsrs_params", "params",
            "FSRS model parameters, as a list of numbers; [] = Anki's defaults",
            confirm="recalculates the memory state of all cards of the preset; their future intervals change"),
    Setting("fsrs_optimization_search", "FSRS", "param_search", "search",
            "search for the cards used when optimizing the parameters; '' = the preset's cards"),
    Setting("fsrs_health_check", "FSRS", "fsrs_health_check", "bool", "check the fit when optimizing (slower)",
            scope=COLLECTION),
    Setting("reschedule_cards_on_change", "FSRS", "fsrs_reschedule", "bool",
            "for this one call only, always false when read: also reschedule existing cards. Needs FSRS and a change "
            "of fsrs, desired_retention, desired_retention_this_deck, fsrs_parameters or easy_days in the same call",
            scope=COLLECTION, confirm="changes the due dates of many existing cards"),

    Setting("easy_days", "Easy days", "easy_days_percentages", "easy_days",
            "review load per weekday, e.g. {'saturday': 'reduced', 'sunday': 'minimum'}; other days stay as they are"),

    Setting("maximum_interval_days", "Advanced", "maximum_review_interval", "int", "longest interval allowed",
            1, 36500),
    Setting("starting_ease", "Advanced", "initial_ease", "float", "SM-2: ease of a new card", 1.31, 5),
    Setting("easy_bonus", "Advanced", "easy_multiplier", "float", "SM-2: extra factor for Easy", 1, 5),
    Setting("interval_modifier", "Advanced", "interval_multiplier", "float", "SM-2: factor for all intervals", 0.5, 2),
    Setting("hard_interval", "Advanced", "hard_multiplier", "float", "SM-2: factor for Hard", 0.5, 1.3),
    Setting("new_interval", "Advanced", "lapse_multiplier", "float", "SM-2: factor for the interval after a lapse",
            0, 1),
    Setting("historical_retention", "Advanced", "historical_retention", "float",
            "FSRS: assumed retention where the review history is missing", 0.7, 0.97),
    Setting("ignore_reviews_before", "Advanced", "ignore_revlogs_before_date", "date",
            "FSRS: ignore cards reviewed before this date when optimizing (YYYY-MM-DD); '' = off"),
    Setting("custom_scheduling", "Advanced", "card_state_customizer", "code",
            "read-only: JavaScript that Anki runs during reviews; change it in Anki", scope=COLLECTION, readonly=True),
)

PREFERENCES: Tuple[Setting, ...] = (
    Setting("next_day_starts_at_hour", "Scheduler", "rollover", "int", "hour when a new study day begins", 0, 23,
            section="scheduling"),
    Setting("learn_ahead_limit_minutes", "Scheduler", "learn_ahead_secs", "int",
            "show learning cards this many minutes early when nothing else is due", 0, 999,
            section="scheduling", factor=60),
    Setting("timebox_minutes", "Scheduler", "time_limit_secs", "int",
            "break reminder after this many minutes (0 = off)", 0, 9999, section="reviewing", factor=60),
    Setting("show_remaining_due_counts", "Review", "show_remaining_due_counts", "bool",
            "show the due counts during review", section="reviewing"),
    Setting("show_intervals_on_buttons", "Review", "show_intervals_on_buttons", "bool",
            "show the next interval above the answer buttons", section="reviewing"),
    Setting("show_audio_play_buttons", "Review", "hide_audio_play_buttons", "bool",
            "show play buttons on cards with audio", section="reviewing", inverted=True),
    Setting("interrupt_audio_when_answering", "Review", "interrupt_audio_when_answering", "bool",
            "stop audio when answering", section="reviewing"),
    Setting("render_latex", "Review", "render_latex", "bool",
            "generate LaTeX images (only safe with decks you trust)", section="editing"),
    Setting("load_balancer", "Hidden in Anki", "load_balancer_enabled", "bool", "spread reviews evenly over days",
            section="reviewing"),
    Setting("fsrs_short_term_with_steps", "Hidden in Anki", "fsrs_short_term_with_steps_enabled", "bool",
            "let FSRS schedule within a day even when learning steps are set", section="reviewing"),
    FSRS,
    Setting("spacebar_rates_card", "Review", "spacebar_rates_card", "bool",
            "the space bar also rates the card (computer only, not the cloud version)", section="desktop"),
    Setting("answer_keys", "Review", "answer_keys", "answer_keys",
            "extra keys for the answer buttons, e.g. {'again': '1', 'good': 'g'}; other buttons stay as they are "
            "(computer only, not the cloud version)", section="desktop"),
)

DECK_BY_KEY = {s.key: s for s in DECK_OPTIONS}
PREF_BY_KEY = {s.key: s for s in PREFERENCES}
# Anki reschedules only when one of these changes in the same save.
RESCHEDULE_WITH = ("fsrs", "desired_retention", "desired_retention_this_deck", "fsrs_parameters", "easy_days")
# Sort orders that Anki's screen resets, because they make no sense after a random gather order.
SORT_CONFLICTS = {"random_notes": ("card_type_then_random", "random_note_then_card_type"),
                  "random_cards": ("card_type_then_random", "random_note_then_card_type", "random")}
_PARAM_FIELDS = ("fsrs_params_6", "fsrs_params_5", "fsrs_params_4", "fsrs_weights")  # newest first


class Refused(ValueError):
    """A call that must not change anything; `extra` goes into the error result."""

    def __init__(self, message: str, **extra: Any):
        super().__init__(message)
        self.extra = extra


# ---------------------------------------------------------------- documentation


def allowed(s: Setting) -> str:
    text = {
        "int": "%g-%g" % (s.lo, s.hi), "float": "%g-%g" % (s.lo, s.hi), "bool": "true/false",
        "choice": ", ".join(s.choices), "steps": "numbers with s, m, h or d", "params": "list of numbers",
        "date": "date or ''", "search": "Anki search", "easy_days": ", ".join(DAY_LOAD),
        "answer_keys": "key per button (%s)" % ", ".join(EASES), "code": "read-only",
    }[s.kind]
    return text + (" or null (= off)" if s.nullable else "")


def describe(s: Setting) -> str:
    out = "%s. Allowed: %s" % (s.help, allowed(s))
    if s.scope != PRESET and not s.section:
        out += ". Applies to: " + s.scope
    if s.confirm:
        out += ". Needs confirm: " + s.confirm
    return out


def help_dict(table: Iterable[Setting]) -> Dict[str, str]:
    return {s.key: describe(s) for s in table}


def schema(table: Iterable[Setting], example: str) -> Dict[str, Any]:
    """JSON schema of the `settings` argument."""
    props: Dict[str, Any] = {}
    for s in table:
        p: Dict[str, Any] = {"description": describe(s)}
        kind = {"int": "integer", "float": "number", "bool": "boolean", "choice": "string", "search": "string",
                "easy_days": "object", "answer_keys": "object"}.get(s.kind)
        if s.readonly:
            continue
        if kind:
            p["type"] = [kind, "null"] if s.nullable else kind
        if s.kind in ("int", "float"):
            p["minimum"], p["maximum"] = s.lo, s.hi
        if s.kind == "choice":
            p["enum"] = list(s.choices)
        props[s.key] = p
    return {"type": "object", "description": "e.g. " + example, "properties": props}


def markdown() -> str:
    out: List[str] = []
    for title, table in (("`set_deck_options`", DECK_OPTIONS), ("`set_preferences`", PREFERENCES)):
        out += ["#### " + title, "", "| Group | Key | Allowed | Meaning | Applies to | `confirm` |",
                "|---|---|---|---|---|---|"]
        for s in table:
            scope = ("this computer" if s.section == "desktop" else COLLECTION if s.section else s.scope)
            out.append("| %s | `%s` | %s | %s | %s | %s |" % (
                s.group, s.key, allowed(s), s.help, scope, "yes: " + s.confirm if s.confirm else ""))
        out.append("")
    return "\n".join(out)


# ---------------------------------------------------------------- validation


def _number(v: Any) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        raise ValueError("expected a number")
    try:
        n = float(v)
    except ValueError:
        raise ValueError("expected a number, got %r" % (v,))
    except OverflowError:
        raise ValueError("number too large")
    if not math.isfinite(n):
        raise ValueError("expected a number, got %r" % (v,))
    return n


def _bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    if str(v).lower() in ("true", "on", "yes", "1"):
        return True
    if str(v).lower() in ("false", "off", "no", "0"):
        return False
    raise ValueError("expected true or false")


def steps_in(v: Any) -> List[float]:
    """['1m', '10m', '1d'] or '1m 10m' or [1, 10] (minutes) -> minutes."""
    if isinstance(v, str):
        v = v.replace(",", " ").split()
    if not isinstance(v, (list, tuple)):
        raise ValueError("expected a list of steps, e.g. ['1m', '10m']")
    units, out = {"s": 1 / 60, "m": 1, "h": 60, "d": 1440}, []
    for item in v:
        text = item.strip().lower() if isinstance(item, str) else item
        factor = 1.0
        if isinstance(text, str) and text[-1:] in units:
            factor, text = units[text[-1]], text[:-1]
        minutes = _number(text) * factor
        if not 0 < minutes <= MAX_STEP_MINUTES:
            raise ValueError("each step must be more than 0 and at most 36500d")
        out.append(minutes)
    return out


def steps_out(minutes: Iterable[float]) -> List[str]:
    def one(m: float) -> str:
        for unit, size in (("d", 1440), ("h", 60), ("m", 1)):
            if m >= size and abs(m / size - round(m / size)) < 1e-6:
                return "%d%s" % (round(m / size), unit)
        return "%.7gs" % (m * 60)
    return [one(float(m)) for m in minutes]


def _named(v: Any, names: Iterable[str], example: str) -> Dict[str, Any]:
    if not isinstance(v, dict) or not v:
        raise ValueError("expected an object, e.g. %s" % example)
    unknown = [str(k) for k in v if k not in names]
    if unknown:
        raise ValueError("unknown name(s) %s; use %s" % (", ".join(unknown), ", ".join(names)))
    return v


def parse(s: Setting, v: Any) -> Any:
    """The value as Anki stores it. Raises ValueError; never rounds or clamps."""
    if s.readonly:
        raise ValueError("is read-only here; change it in Anki's deck options")
    if v is None and s.nullable:
        return None
    if s.kind in ("int", "float"):
        n = _number(v)
        if s.kind == "int" and n != int(n):
            raise ValueError("must be a whole number")
        if not s.lo <= n <= s.hi:
            raise ValueError("must be between %g and %g" % (s.lo, s.hi))
        return int(n) if s.kind == "int" else n
    if s.kind == "bool":
        return _bool(v)
    if s.kind == "choice":
        if not isinstance(v, str) or v not in s.choices:
            raise ValueError("use one of: %s" % ", ".join(s.choices))
        return s.choices[v]
    if s.kind == "steps":
        return steps_in(v)
    if s.kind == "params":
        if not isinstance(v, (list, tuple)):
            raise ValueError("expected a list of numbers ([] = Anki's defaults)")
        return [_number(x) for x in v]
    if s.kind == "date":
        if not isinstance(v, str) or (v and not re.match(r"\d{4}-\d\d-\d\d\Z", v)):
            raise ValueError("expected a date as YYYY-MM-DD, or '' for off")
        if v:
            try:
                day = dt.date(*map(int, v.split("-")))
            except ValueError:
                raise ValueError("%s is not a valid date" % v)
            if not dt.date(1970, 1, 1) <= day <= dt.date.today():
                raise ValueError("must be between 1970-01-01 and today")
        return v
    if s.kind == "search":
        if not isinstance(v, str):
            raise ValueError("expected a text")
        return v
    if s.kind == "easy_days":
        for x in _named(v, DAYS, "{'sunday': 'minimum'}").values():
            if not isinstance(x, str) or x not in DAY_LOAD:
                raise ValueError("use one of: %s" % ", ".join(DAY_LOAD))
        return {DAYS.index(k): DAY_LOAD[x] for k, x in v.items()}
    if s.kind == "answer_keys":
        for x in _named(v, EASES, "{'good': 'g'}").values():
            if not isinstance(x, str) or not x.isprintable():
                raise ValueError("each key must be a text, e.g. 'g'")
        return {EASES[k]: x for k, x in v.items()}
    raise AssertionError(s.kind)


def parse_all(table: Dict[str, Setting], settings: Any, example: str) -> Dict[str, Any]:
    if not isinstance(settings, dict) or not settings:
        raise Refused("settings must be an object, e.g. " + example, available=help_dict(table.values()))
    unknown = [str(k) for k in settings if k not in table]
    if unknown:
        raise Refused("Unknown setting(s): %s. Nothing was changed." % ", ".join(unknown),
                      available=help_dict(table.values()))
    out, errors = {}, []
    for k, v in settings.items():
        try:
            out[k] = parse(table[k], v)
        except ValueError as e:
            errors.append("%s: %s" % (k, e))
    if errors:
        raise Refused("; ".join(errors) + ". Nothing was changed.")
    return out


def _check_confirm(table: Dict[str, Setting], changed: Iterable[str], confirm: Any) -> None:
    need = {k: table[k].confirm for k in changed if table[k].confirm}
    if need and confirm is not True:
        raise Refused("Nothing was changed. Tell the user what this does and, only after they explicitly agree, "
                      "call again with confirm: true.", needs_confirm=need)


# ---------------------------------------------------------------- reading


def _clean(x: float) -> float:
    return float("%.7g" % x)  # Anki stores 32-bit floats: 0.9 comes back as 0.8999999761581421


def _has(message: Any, field: str) -> bool:
    return field in message.DESCRIPTOR.fields_by_name


def _show(s: Setting, raw: Any) -> Any:
    """Anki's value -> the value used by the tools."""
    if raw is None:
        return None
    if s.kind == "float":
        return _clean(raw)
    if s.kind == "choice":
        return next((name for name, n in s.choices.items() if n == raw), "unknown (%s)" % raw)
    if s.kind == "steps":
        return steps_out(raw)
    if s.kind == "params":
        return [_clean(x) for x in raw]
    if s.kind == "easy_days":
        loads = list(raw) if len(raw) == 7 else [1.0] * 7  # as Anki's screen does
        names = {n: name for name, n in DAY_LOAD.items()}
        return {d: names.get(x, _clean(x)) for d, x in zip(DAYS, loads)}
    return raw


def _raw_option(s: Setting, info: Any, conf: Any) -> Any:
    """Raises KeyError if this Anki version does not have the setting."""
    if s.key == "reschedule_cards_on_change":
        return False
    if s.kind == "params":
        fields = [f for f in _PARAM_FIELDS if _has(conf, f)]
        if not fields:
            raise KeyError(s.key)
        return next((list(getattr(conf, f)) for f in fields if len(getattr(conf, f))), [])
    source = {PRESET: conf, DECK: info.current_deck.limits, COLLECTION: info}[s.scope]
    if not _has(source, s.field):
        raise KeyError(s.key)
    if s.scope == DECK:
        active = getattr(source, s.field + "_active", True)
        return getattr(source, s.field) if active and source.HasField(s.field) else None
    raw = getattr(source, s.field)
    return list(raw) if s.kind in ("steps", "easy_days") else raw


def _load(col: Any, did: int) -> Tuple[Any, Any]:
    info = col.decks.get_deck_configs_for_update(did)
    preset = next(c.config for c in info.all_config if c.config.id == info.current_deck.config_id)
    return info, preset


def read_deck_options(col: Any, did: int) -> Dict[str, Any]:
    info, preset = _load(col, did)
    out = {}
    for s in DECK_OPTIONS:
        try:
            out[s.key] = _show(s, _raw_option(s, info, preset.config))
        except KeyError:
            pass  # not in this Anki version
    return out


def read_preferences(col: Any, pm: Any = None) -> Dict[str, Any]:
    """pm: the desktop app's profile manager, or None (cloud version)."""
    prefs, out = col.get_preferences(), {}
    for s in PREFERENCES:
        if s is FSRS:
            out[s.key] = bool(col.get_config("fsrs", False))
        elif s.section == "desktop":
            if s.kind == "answer_keys" and hasattr(pm, "get_answer_key"):
                out[s.key] = {name: pm.get_answer_key(ease) or "" for name, ease in EASES.items()}
            elif s.kind == "bool" and hasattr(pm, s.field):
                out[s.key] = bool(getattr(pm, s.field)())
        elif _has(getattr(prefs, s.section), s.field):
            raw = getattr(getattr(prefs, s.section), s.field)
            out[s.key] = (raw != s.inverted) if s.kind == "bool" else raw // s.factor
    return out


# ---------------------------------------------------------------- writing


def _save(col: Any, did: int, info: Any, config: Any, **collection_wide: Any) -> Any:
    """Save like Anki's deck options screen: everything that is not changed is passed back as it is."""
    from anki.deck_config_pb2 import UpdateDeckConfigsRequest
    req = UpdateDeckConfigsRequest(target_deck_id=did, configs=[config], limits=info.current_deck.limits)
    for name in ("new", "review"):
        # An expired "today only" limit is still reported; passing it back would switch it on again.
        if not getattr(req.limits, name + "_today_active"):
            req.limits.ClearField(name + "_today")
    for f in ("card_state_customizer", "new_cards_ignore_review_limit", "fsrs", "apply_all_parent_limits",
              "fsrs_health_check"):
        if _has(req, f) and _has(info, f):
            setattr(req, f, getattr(info, f))
    for f, v in collection_wide.items():
        setattr(req, f, v)
    return col.decks.update_deck_configs(req)


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, (list, tuple)):
        return isinstance(b, (list, tuple)) and len(a) == len(b) and all(map(_same, a, b))
    if isinstance(a, float) or isinstance(b, float):
        return a is not None and b is not None and math.isclose(a, b, rel_tol=1e-5, abs_tol=1e-7)
    return a == b


def _due(col: Any) -> Dict[int, int]:
    return dict(col.db.execute("select id, due from cards"))


def write_deck_options(col: Any, did: int, settings: Any, own_preset: bool = False,
                       confirm: Any = False) -> Tuple[Dict[str, Any], Any]:
    """Validate everything, then save once. own_preset: give the deck its own copy of the preset first (only
    done if a preset option is set). Returns the result and Anki's description of the change."""
    from anki.deck_config_pb2 import DeckConfig
    values = parse_all(DECK_BY_KEY, settings, '{"maximum_answer_seconds": 120}')
    info, preset = _load(col, did)
    new = DeckConfig()
    new.CopyFrom(preset)
    before, wanted = {}, {}
    for k, v in values.items():
        s = DECK_BY_KEY[k]
        try:
            before[k] = _raw_option(s, info, new.config)
        except KeyError:
            raise Refused("%s: this Anki version does not have this option. Nothing was changed." % k)
        if s.kind == "easy_days":
            loads = list(before[k]) if len(before[k]) == 7 else [1.0] * 7
            v = [v.get(i, x) for i, x in enumerate(loads)]
        elif s.kind == "search" and v:
            try:
                col.find_cards(v)
            except Exception as e:
                raise Refused("%s: %s. Nothing was changed." % (k, html_free(e)))
        wanted[k] = v

    def result_of(key: str) -> Any:  # the value after this call
        return _show(DECK_BY_KEY[key], wanted[key] if key in wanted else
                     _raw_option(DECK_BY_KEY[key], info, preset.config))

    # Combinations
    if {"graduating_interval_days", "easy_interval_days"} & set(values) and \
            result_of("easy_interval_days") < result_of("graduating_interval_days"):
        raise Refused("easy_interval_days must not be smaller than graduating_interval_days. Nothing was changed.")
    if {"new_card_gather_order", "new_card_sort_order"} & set(values):
        gather, sort = result_of("new_card_gather_order"), result_of("new_card_sort_order")
        if sort in SORT_CONFLICTS.get(gather, ()):
            raise Refused("new_card_sort_order %s cannot be combined with new_card_gather_order %s; set "
                          "new_card_sort_order to card_type or order_gathered too. Nothing was changed." % (sort, gather))
    if "retrievability" in str(settings.get("review_sort_order")) and not result_of("fsrs"):
        raise Refused("review_sort_order: retrievability orders need FSRS. Nothing was changed.")
    changed = [k for k in values if not _same(before[k], wanted[k])]
    reschedule = bool(values.get("reschedule_cards_on_change"))
    if reschedule and not (result_of("fsrs") and set(changed) & set(RESCHEDULE_WITH)):
        raise Refused("reschedule_cards_on_change needs FSRS and, in the same call, a change of one of: %s. "
                      "Nothing was changed." % ", ".join(RESCHEDULE_WITH))
    _check_confirm(DECK_BY_KEY, changed, confirm)

    # Apply to copies of Anki's messages
    collection_wide: Dict[str, Any] = {}
    for k in changed:
        s, v = DECK_BY_KEY[k], wanted[k]
        if s.scope == COLLECTION:
            collection_wide[s.field] = v
        elif s.scope == DECK:
            limits = info.current_deck.limits
            if v is None:
                limits.ClearField(s.field)
            else:
                setattr(limits, s.field, v)
            if _has(limits, s.field + "_active"):
                setattr(limits, s.field + "_active", v is not None)
        elif s.kind == "params":
            for f in (f for f in _PARAM_FIELDS if _has(new.config, f)):
                del getattr(new.config, f)[:]
            getattr(new.config, next(f for f in _PARAM_FIELDS if _has(new.config, f))).extend(v)
        elif isinstance(v, list):
            del getattr(new.config, s.field)[:]
            getattr(new.config, s.field).extend(v)
        else:
            setattr(new.config, s.field, v)
    copied = own_preset and any(DECK_BY_KEY[k].scope == PRESET for k in values)
    if copied:
        new.id, new.name = 0, col.decks.name(did)  # id 0: Anki adds it as a new preset for this deck

    changes = None
    due = _due(col) if reschedule else {}
    if changed or copied:
        try:
            changes = _save(col, did, info, new, **collection_wide)
        except Exception as e:  # e.g. FSRS parameters that Anki rejects; Anki rolls the whole save back
            raise Refused("%s: %s. Nothing was changed." % (", ".join(changed), html_free(e)))
        # Anki replaces values it does not like without an error. If that happens, take the save back.
        info2, preset2 = _load(col, did)
        wrong = [k for k in changed if k != "reschedule_cards_on_change"
                 and not _same(wanted[k], _raw_option(DECK_BY_KEY[k], info2, preset2.config))]
        if wrong:
            col.undo()
            raise Refused("Anki did not accept the value of %s. Nothing was changed." % ", ".join(wrong))
    after = read_deck_options(col, did)
    if reschedule:
        after["reschedule_cards_on_change"] = True
    out: Dict[str, Any] = {
        "changed": {k: {"from": _show(DECK_BY_KEY[k], before[k]), "to": after[k]} for k in values}}
    wide = [k for k in values if DECK_BY_KEY[k].scope == COLLECTION]
    if wide:
        out["applies_to_whole_collection"] = wide
    if reschedule:
        out["rescheduled_cards"] = sum(due.get(c) != d for c, d in _due(col).items())
    out["_copied"] = copied
    return out, changes


def html_free(e: Exception) -> str:
    return re.sub(r"[\u2068\u2069]|<[^>]+>|`", "", str(e)).strip().rstrip(".")


def write_preferences(col: Any, settings: Any, confirm: Any = False, pm: Any = None) -> Tuple[Dict[str, Any], Any]:
    values = parse_all(PREF_BY_KEY, settings, '{"timebox_minutes": 20}')
    before = read_preferences(col, pm)
    missing = [k for k in values if k not in before]
    if missing:
        desktop = [k for k in missing if PREF_BY_KEY[k].section == "desktop"]
        raise Refused("%s: %s. Nothing was changed." % (
            ", ".join(desktop or missing),
            "stored in the Anki app on the computer, not in the collection, so only the add-on can change it"
            if desktop and pm is None else "this Anki version does not have this preference"))
    changed = []
    for k, v in values.items():
        if PREF_BY_KEY[k].kind == "answer_keys":
            if any(before[k][name] != v[ease] for name, ease in EASES.items() if ease in v):
                changed.append(k)
        elif before[k] != v:
            changed.append(k)
    _check_confirm(PREF_BY_KEY, changed, confirm)

    in_collection = [k for k in changed if PREF_BY_KEY[k].section not in ("", "desktop")]
    changes = None
    if in_collection or "fsrs" in changed:
        step = col.add_custom_undo_entry("Study settings")  # one undo takes back the whole call
        try:
            if in_collection:
                prefs = col.get_preferences()
                for k in in_collection:
                    s, v = PREF_BY_KEY[k], values[k]
                    setattr(getattr(prefs, s.section), s.field, (v != s.inverted) if s.kind == "bool" else v * s.factor)
                col.set_preferences(prefs)
            if "fsrs" in changed:
                info, preset = _load(col, 1)  # any normal deck will do; the default deck always exists
                _save(col, 1, info, preset, fsrs=values["fsrs"])
        except Exception:
            col.merge_undo_entries(step)
            col.undo()
            raise
        changes = col.merge_undo_entries(step)
    for k in changed:
        if k == "answer_keys":
            for ease, key in values[k].items():
                pm.set_answer_key(ease, key)
        elif PREF_BY_KEY[k].section == "desktop":
            getattr(pm, "set_" + PREF_BY_KEY[k].field)(values[k])
    if any(PREF_BY_KEY[k].section == "desktop" for k in changed):
        pm.save()
    after = read_preferences(col, pm)
    out: Dict[str, Any] = {"changed": {k: {"from": before[k], "to": after[k]} for k in values}}
    if "fsrs" in values:
        out["applies_to_whole_collection"] = ["fsrs"]
    return out, changes


if __name__ == "__main__":
    print(markdown())
