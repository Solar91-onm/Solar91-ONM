"""The windows and averages behind the Generation tile. Pure functions, no I/O.

Everything here works in Asia/Kolkata (``app.core.timeutil``). The SolarSmart API reports in
IST and so do the people reading the tile, so "yesterday" is IST yesterday — never
``date.today()`` on a UTC server, which would roll over 5.5 hours late.
"""
from __future__ import annotations

from dataclasses import dataclass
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


def portfolio_totals(plants: list[PlantGeneration]) -> tuple[float | None, float | None]:
    """Portfolio ``(avg_daily, yesterday)``: the sum across plants, or ``None`` when blank.

    Per-plant averages are summed rather than dividing one grand total by one day count:
    coverage is ragged (plant A has 18 days, plant B has 16), and summing the per-plant
    averages gives average daily portfolio output under that raggedness. Dividing a combined
    total by a combined day count would not.

    ``None`` means "no data" and must render as the tile's em-dash, never as a zero.
    """
    averages = [p.avg_daily for p in plants if p.avg_daily is not None]
    yesterdays = [p.yesterday for p in plants if p.yesterday is not None]
    return (
        sum(averages) if averages else None,
        sum(yesterdays) if yesterdays else None,
    )
