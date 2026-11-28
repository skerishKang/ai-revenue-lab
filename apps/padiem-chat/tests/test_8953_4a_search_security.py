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
