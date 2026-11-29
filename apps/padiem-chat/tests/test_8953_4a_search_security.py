"""#8953 4A default search visibility regression, Windows test folder only."""
import json
import shutil
import subprocess
import sys
import pytest
from app.claw_pc_search_command import pc_search_command
PS=shutil.which("powershell.exe")
@pytest.mark.skipif(sys.platform!="win32" or not PS,reason="Windows")
def test_hidden_system_directories_are_not_content_searched(tmp_path):
    root=tmp_path/"approved"
    root.mkdir()
    for category,attribute in (("hidden","+h"),("system","+s")):
        folder=root/category
        folder.mkdir()
        (folder/"secret.txt").write_text("PRIVATE_NEEDLE_8953",encoding="utf-8")
        subprocess.run(["attrib",attribute,str(folder)],check=True)
    (root/"public.txt").write_text("PUBLIC_NEEDLE_8953",encoding="utf-8")
    for query,expected in (("PRIVATE_NEEDLE_8953",0),("PUBLIC_NEEDLE_8953",1)):
        script=pc_search_command(roots=[{"label":"approved","path":str(root)}],query=query,mode="content")
        file=tmp_path/"search.ps1"
        file.write_text(script,encoding="utf-8-sig")
        p=subprocess.run([PS,"-NoProfile","-NonInteractive","-File",str(file)],capture_output=True,text=True,timeout=20)
        assert p.returncode==0,p.stderr
        result=json.loads(p.stdout)
        assert result["count"]==expected,result


@pytest.mark.skipif(sys.platform != "win32" or not PS, reason="Windows")
def test_cached_guard_excludes_hidden_system_junction_and_nested_junction_root(tmp_path):
    root = tmp_path / "approved"
    root.mkdir()
    (root / "visible_4a_token.txt").write_text("PUBLIC_4A_TOKEN", encoding="utf-8")
    for name, flag in (("hidden", "+h"), ("system", "+s")):
        folder = root / name
        folder.mkdir()
        (folder / "secret_4a_token.txt").write_text("PRIVATE_4A_TOKEN", encoding="utf-8")
        subprocess.run(["attrib", flag, str(folder)], capture_output=True, check=True)
    sibling = tmp_path / "sibling"
    sibling.mkdir()
    (sibling / "private_4a_token.txt").write_text("PRIVATE_4A_TOKEN", encoding="utf-8")
    link = root / "link_4a_token"
    made = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(sibling)],
        capture_output=True, text=True,
    )
    if made.returncode:
        pytest.skip("test junction could not be created")

    def search(folder, mode, query):
        script = pc_search_command(
            roots=[{"label": "test", "path": str(folder)}], mode=mode,
            query=query, limit=50,
        )
        script_file = tmp_path / "command.ps1"
        script_file.write_text(script, encoding="utf-8-sig")
        run = subprocess.run(
            [PS, "-NoProfile", "-NonInteractive", "-File", str(script_file)],
            capture_output=True, text=True, timeout=25,
        )
        assert run.returncode == 0, run.stderr
        return json.loads(run.stdout.strip())

    name_result = search(root, "name", "4a_token")
    assert name_result["count"] == 1, name_result
    assert name_result["entries"][0]["path"] == "visible_4a_token.txt"
    content_result = search(root, "content", "PRIVATE_4A_TOKEN")
    assert content_result["count"] == 0, content_result

    # The allowed-looking root itself must not go through a junction.
    through_link = search(link, "name", "private_4a_token")
    assert through_link["count"] == 0, through_link
