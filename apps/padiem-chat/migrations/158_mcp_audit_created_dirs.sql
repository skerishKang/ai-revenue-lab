-- #9124-13: how many folders one verified admin PC write created, if any.
-- The count only; folder paths stay in the PC account/tool result, never here.
ALTER TABLE padiem_mcp_audit ADD COLUMN created_dirs_count INTEGER;
