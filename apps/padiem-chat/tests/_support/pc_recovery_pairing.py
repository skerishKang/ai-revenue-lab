"""Minimal active owner-link fixture for command-dispatch tests."""
from types import SimpleNamespace


def active_owner_pairing(owner, device):
    async def active_link(*, user_id):
        if user_id == owner:
            return [{"link_id": "link-owner", "mesh_node_id": device}]
        return []

    return SimpleNamespace(list_helper_update_preferences=active_link)
