"""Wire identity of the reviewed Chat PC browser command (#9907)."""

# Match this exact pre-existing prefix with the browser reference. File routes
# accept caller-provided references; they do not emit this script preamble.
BROWSER_COMMAND_PREFIX = (
    "$ErrorActionPreference='SilentlyContinue';"
    "$req=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String("
)