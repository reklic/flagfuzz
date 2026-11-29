"""Seeds a demo project in Flagsmith so `docker compose up` works out of the box."""

from __future__ import annotations

from .client import Flagsmith
from .engine import Config

DEMO_FLAGS = [
    ("new_cart", "New cart engine: totals in integer cents instead of float dollars"),
    ("express_checkout", "One-click express payment path"),
    ("promo_codes", "Accept promo codes such as SAVE10"),
    ("free_shipping", "Free shipping on orders of $50 or more"),
    ("dark_mode", "Dark theme for the storefront"),
]


def ensure_demo(config: Config, client: Flagsmith) -> None:
    """Create the demo organisation, project, baseline environment and flags if missing."""
    client.authenticate(allow_signup=True)
    project = client.find_project(config.project)
    if not project:
        organisations = client.organisations()
        organisation = organisations[0] if organisations else client.create_organisation("FlagFuzz Demo")
        project = client.create_project(config.project, organisation["id"])
    if not client.find_environment(project["id"], config.baseline_env):
        client.create_environment(config.baseline_env, project["id"])
    existing = {feature["name"] for feature in client.features(project["id"])}
    for name, description in DEMO_FLAGS:
        if name not in existing:
            client.create_feature(project["id"], name, description, default_enabled=False)
