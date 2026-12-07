"""News trading: a pending-order grid around scheduled high-impact releases (NFP first), on its own MT5 account.

    rules.py     the settings, their defaults and checks, and the lot ladder
    sim.py       the tick-by-tick simulation used by the backtester and the research scripts
    terminal.py  the separate news MT5 terminal (its own Wine bridge), on its own thread
    calendar.py  upcoming releases: ForexFactory's weekly feed, a NFP rule, and events added by hand
    engine.py    the live loop: arm before the release, trail fast, flatten, journal
    backtest.py  ticks from MT5 (cached) and the backtest / variation runs
    models.py    settings, the event journal
"""
