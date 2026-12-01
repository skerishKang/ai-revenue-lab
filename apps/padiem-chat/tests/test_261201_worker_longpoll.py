"""Regression: MCP shell read waits at most 20 seconds and wakes on change."""
from types import SimpleNamespace
import pytest
from app import mcp_gateway_shell as shell

def request(deadline=None):
    return SimpleNamespace(state=SimpleNamespace(mcp_response_deadline=deadline))

def result(status="running", **kwargs):
    return {"status":status,"output":"","bytes_returned":0,"committed_bytes":0,**kwargs}

@pytest.mark.asyncio
async def test_ended_and_fresh_output_return_immediately(monkeypatch):
    async def no_sleep(seconds):
        raise AssertionError("unexpected wait")
    monkeypatch.setattr(shell.asyncio,"sleep",no_sleep)
    for answer in ({"status":"completed","output":"done","committed_bytes":4},
                   {"status":"running","output":"new","bytes_returned":3},
                   {"status":"denied"}):
        async def snapshot(*a,**k):
            return answer
        monkeypatch.setattr(shell,"_job_snapshot",snapshot)
        assert await shell.execute_pc_shell_read(request(),identity={},subject_id="s",
                     arguments={"job_id":"dsp_"+"a"*32}) is answer

@pytest.mark.asyncio
async def test_wait_until_terminal(monkeypatch):
    now=[0.0]; reads=[]
    async def sleep(s):
        now[0]+=s
    async def snapshot(*a,**k):
        reads.append(1)
        return {"status":"completed","output":"yes","bytes_returned":3} if len(reads)==4 else result()
    monkeypatch.setattr(shell,"_NOW",lambda:now[0])
    monkeypatch.setattr(shell.asyncio,"sleep",sleep)
    monkeypatch.setattr(shell,"_job_snapshot",snapshot)
    answer=await shell.execute_pc_shell_read(request(),identity={},subject_id="s",
                 arguments={"job_id":"dsp_"+"a"*32})
    assert answer["status"]=="completed" and now[0]==3.0 and len(reads)==4

@pytest.mark.asyncio
@pytest.mark.parametrize("deadline,expected",[(None,20.0),(6.0,5.0)])
async def test_never_ending_job_has_hard_limit(monkeypatch,deadline,expected):
    now=[0.0];reads=[]
    async def sleep(s):
        assert 0 < s <= 1.0
        now[0]+=s
    async def snapshot(*a,**k):
        reads.append(1)
        return result()
    monkeypatch.setattr(shell,"_NOW",lambda:now[0])
    monkeypatch.setattr(shell.asyncio,"sleep",sleep)
    monkeypatch.setattr(shell,"_job_snapshot",snapshot)
    answer=await shell.execute_pc_shell_read(request(deadline),identity={},subject_id="s",
                 arguments={"job_id":"dsp_"+"a"*32})
    assert answer["status"]=="running" and now[0]==expected and len(reads)<=21
