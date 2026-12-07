"""Daily generation: the SolarSmart Developer API client, the daily sync, and the portal read.

The Generation tile on the Command Center reads ``plant_daily_generation``, a local table this
module fills once a day. It never calls SolarSmart from a request handler: the API is per-site,
so one portfolio page load would be one HTTP round trip per plant.

* ``client``  — the HTTP client for the three enabled routes
* ``calc``    — the window and averaging rules (pure functions, no I/O)
* ``sync``    — the daily job that fills the local table
* ``service`` — the scoped read behind ``GET /api/portal/generation``
"""
