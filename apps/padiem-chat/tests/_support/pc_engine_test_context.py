from app.oracle_mesh_read_return_routes import EXECUTION_MODE_MESH


class Identity:
    async def resolve_connector_owner_scope(self, *, session_id):
        return {"account_ref": "test-account", "workspace_ref": "test-workspace"}


class Source:
    configured = True
    execution_mode = EXECUTION_MODE_MESH

    def command_target(self, *, account_ref, device_id=None):
        return None
