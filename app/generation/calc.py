"""The windows and averages behind the Generation tile. Pure functions, no I/O.

Everything here works in Asia/Kolkata (``app.core.timeutil``). The SolarSmart API reports in
IST and so do the people reading the tile, so "yesterday" is IST yesterday — never
``date.today()`` on a UTC server, which would roll over 5.5 hours late.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from app.core.timeutil import business_today

MONTH_TO_DATE = "month-to-date"
LAST_30_DAYS = "last-30-days"

#: Unit of ``generation`` in the SolarSmart DGR, used for the tile's label. The reference does
#: not state it, but its own worked example fixes it: generation 500 against dc_capacity 125
#: gives cuf_gen 16.6667 %, i.e. 500 / (125 x 24), and generation_per_kw 4. A number that is
#: 4 per kW of DC capacity per day is a daily specific yield in kWh/kWp — typical for India —
#: so ``generation`` is kWh and ``dc_capacity`` is kW. Confirm against one real day with
#: ``scripts/check_solarsmart_day.py`` before trusting the label on a new key.
GENERATION_UNIT = "kWh"


@dataclass(frozen=True)
class Window:
    """The inclusive date range the tile averages over, and why that range."""

    start: date
    end: date  # always yesterday in IST: today is still being generated
    basis: str

    @property
    def elapsed_days(self) -> int:
        return (self.end - self.start).days + 1

    def contains(self, day: date) -> bool:
        return self.start <= day <= self.end


def yesterday(today: date | None = None) -> date:
    """The last complete IST day. Today is excluded: its DGR does not exist yet."""
    return (today or business_today()) - timedelta(days=1)


def generation_window(today: date | None = None) -> Window:
    """Month-to-date through yesterday, or the last 30 complete days on the 1st.

    * 8 December  → 1–7 December   (7 days)
    * 19 December → 1–18 December  (18 days)
    * 1 January   → 2–31 December  (30 days) — month-to-date is empty on the 1st, so the
      tile falls back to the last 30 complete days rather than showing nothing. On the 2nd it
      returns to month-to-date with a single day.

    The window resets on the 1st of each month, which is what "avg daily generation this
    month" means to the people reading it.
    """
    end = yesterday(today)
    first_of_month = (today or business_today()).replace(day=1)
    if first_of_month > end:  # the 1st: nothing has completed in this month yet
        return Window(start=end - timedelta(days=29), end=end, basis=LAST_30_DAYS)
    return Window(start=first_of_month, end=end, basis=MONTH_TO_DATE)


def previous_window(window: Window) -> Window:
    """The same number of days, ending the day before ``window`` starts.

    This is what the tile's percentage compares against: 1–18 December is measured against
    13–30 November, not against "last month", so the two sides always cover the same number
    of days and a change cannot be an artefact of comparing 18 days with 30.
    """
    length = window.elapsed_days
    end = window.start - timedelta(days=1)
    return Window(start=end - timedelta(days=length - 1), end=end, basis=window.basis)


def percent_change(current: float | None, previous: float | None) -> float | None:
    """Change from ``previous`` to ``current`` in percent, or ``None`` when it has no meaning.

    ``None`` on either side means one of the two periods has no data at all, and a previous
    value of zero has no percentage to give. The tile shows nothing rather than an arrow that
    cannot be read.
    """
    if current is None or previous is None or previous <= 0:
        return None
    return round((current - previous) / previous * 100.0, 1)


def backfill_window(today: date | None = None, days: int = 30) -> Window:
    """What a plant with no stored generation needs fetched: ``days`` ending yesterday.

    30 days ending yesterday always covers :func:`generation_window` as well, because that
    window is never longer than 30 days — on the 31st it is the 1st to the 30th — so a cold
    start costs one request per plant and no arithmetic about which month it is.
    """
    end = yesterday(today)
    return Window(start=end - timedelta(days=max(1, days) - 1), end=end, basis=LAST_30_DAYS)


@dataclass
class PlantGeneration:
    """One plant's contribution to the tile over the window."""

    site_code: str
    plant_name: str
    mapped: bool = False
    total: float = 0.0
    days: int = 0  # days inside the window that actually have a stored report
    yesterday: float | None = None
    #: The day before ``yesterday``, and the matching window before this one. Both exist only
    #: to answer "against what?" for the two percentages on the tile.
    day_before: float | None = None
    previous_total: float = 0.0
    previous_days: int = 0
    #: Reported value per date inside the window, for this plant's sparkline.
    daily: dict[date, float] = field(default_factory=dict)

    @property
    def previous_avg_daily(self) -> float | None:
        """The same average over the preceding window, on the same divisor rule."""
        return None if self.previous_days <= 0 else self.previous_total / self.previous_days

    @property
    def avg_daily(self) -> float | None:
        """Average daily generation for this plant, or ``None`` when it has no data.

        **Partial windows: the divisor is the days that have data, not the days elapsed.**
        If 18 days have elapsed and only 16 reported, this divides by 16.

        The alternative — dividing by elapsed days — silently understates the average by the
        share of missing days (over 10 % in that example) and the tile has no way to show
        that it is doing so. Dividing by available days answers the question the label asks,
        "what does a typical day produce", and keeps a newly mapped plant or a sync gap from
        dragging the portfolio figure down for the rest of the month.

        The trade-off, deliberately accepted: a plant that is genuinely offline and files no
        report at all is simply absent from the average instead of pulling it down. A real
        zero-generation day is still reported by the API as 0 and does count, so only a
        missing report — not a bad day — is excluded. ``coverage`` in the endpoint payload
        reports elapsed days against days with data so the gap stays inspectable.
        """
        if self.days <= 0:
            return None
        return self.total / self.days


def portfolio_totals(
    plants: list[PlantGeneration],
    daily_totals: dict[date, float],
) -> tuple[float | None, float | None]:
    """Portfolio ``(avg_daily, yesterday)`` from daily plant totals.

    The average is the sum of each day's reported portfolio total divided by the number of
    dates with generation data. This averages the full portfolio output per day instead of
    summing separate per-plant averages, which can overweight plants with patchy coverage.
    """
    averages = list(daily_totals.values())
    yesterdays = [p.yesterday for p in plants if p.yesterday is not None]
    return (
        sum(averages) / len(averages) if averages else None,
        sum(yesterdays) if yesterdays else None,
    )
