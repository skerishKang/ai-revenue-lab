"""Persistent background receipts for the existing Windows command authority.

Inspired by Hermes Agent background process management (MIT, Nous Research).
The portable remote backend is shared with the existing Mesh executor below.
"""
from __future__ import annotations

from datetime import datetime, timezone
import codecs
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
import uuid

from kagent.windows_local_executor import (
    TrustedWindowsExecutionGrant, WindowsSubprocessLocalAgentRuntime,
    _bounded_environment, _require_request_not_future,
)
from kagent.windows_job_object import launch_job_bound_process

from .helper_attempt_store import HelperAttemptStore, is_helper_attempt_id

_JOB = re.compile(r'job_[0-9a-f]{32}\Z')

class BackgroundJobs:
    """Local Windows jobs and their receipts.

    Legacy jobs keep their JSON recovery. Dispatch-backed jobs keep the
    committed start fence and report an unobserved start or exit as uncertain.
    """
    def __init__(self, directory, *, runtime, max_concurrent=2, max_seconds=300):
        if not isinstance(runtime, WindowsSubprocessLocalAgentRuntime):
            raise TypeError('an existing Windows execution runtime is required')
        if type(max_concurrent) is not int or max_concurrent < 1:
            raise ValueError('max_concurrent must be positive')
        if isinstance(max_seconds, bool) or not isinstance(max_seconds, (int, float)) or not 0 < max_seconds < float('inf'):
            raise ValueError('max_seconds must be positive and finite')
        self.root = Path(directory)
        self.root.mkdir(parents=True, exist_ok=True)
        self.runtime = runtime
        self.max_concurrent = max_concurrent
        self.max_seconds = max_seconds
        self.lock = threading.RLock()
        self.active = {}
        self._attempts = HelperAttemptStore(self.root)
        self._stopping_attempts = set()
        for path in self.root.glob('job_*.json'):
            try:
                record = json.loads(path.read_text(encoding='utf-8'))
                if _JOB.fullmatch(path.stem) and record.get('state') == 'running':
                    record.update(state='failed', exit_code=None, finished_at=time.time())
                    self._save(record)
            except (OSError, ValueError, TypeError):
                continue

    def _path(self, job_id, suffix):
        if not isinstance(job_id, str) or not (_JOB.fullmatch(job_id) or is_helper_attempt_id(job_id)):
            raise KeyError('unknown job')
        return self.root / (job_id + suffix)

    def _load(self, job_id):
        if is_helper_attempt_id(job_id):
            return self._attempts.get(job_id)
        try:
            record = json.loads(self._path(job_id, '.json').read_text(encoding='utf-8'))
            if record.get('job_id') != job_id:
                raise KeyError('unknown job')
            return record
        except (OSError, ValueError, TypeError):
            raise KeyError('unknown job') from None

    def _save(self, record):
        path = self._path(record['job_id'], '.json')
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(record, ensure_ascii=False), encoding='utf-8')
        os.replace(temporary, path)

    def start(self, command_spec, *, job_owner, dispatch_id=None, nonce=None):
        """Start locally, using the original claim for a durable helper attempt."""
        if not isinstance(job_owner, str) or not job_owner.strip():
            raise ValueError('job_owner is required')
        now = datetime.now(timezone.utc)
        _require_request_not_future(command_spec, now=now)
        profile, cwd = self.runtime._validate_request(command_spec)
        grant = self.runtime._authorization.authorize(request=command_spec, profile=profile, now=now)
        if not isinstance(grant, TrustedWindowsExecutionGrant):
            raise ValueError('invalid execution grant')
        grant.validate(request=command_spec, profile=profile, now=now)
        with self.lock:
            if dispatch_id is not None or nonce is not None:
                return self._start_attempt(command_spec, cwd, job_owner=job_owner,
                    dispatch_id=dispatch_id, nonce=nonce, fingerprint=grant.request_fingerprint)
            if len(self.active) >= self.max_concurrent:
                raise RuntimeError('background job limit reached')
            if any(self._load(active_id).get('request_id') == command_spec.request_id for active_id in self.active):
                raise RuntimeError('command request is already active')
            job_id = 'job_' + uuid.uuid4().hex
            start_time = time.time()
            record = {'job_id':job_id, 'owner':job_owner, 'state':'running',
                      'request_id':command_spec.request_id,
                      'started_at':start_time, 'finished_at':None, 'exit_code':None}
            self._save(record)
            try:
                self._launch(job_id, command_spec.argv, cwd,
                             timeout=min(self.max_seconds, command_spec.timeout_seconds))
            except BaseException:
                record.update(state='failed', finished_at=time.time())
                self._save(record)
                raise
            return {'job_id':job_id, 'started_at':datetime.fromtimestamp(start_time, timezone.utc).isoformat()}

    def _start_attempt(self, command_spec, cwd, *, job_owner, dispatch_id, nonce, fingerprint):
        record = self._attempts.admit(dispatch_id, nonce=nonce, owner=job_owner,
            request_id=command_spec.request_id, request_fingerprint=fingerprint, cwd=cwd)
        if (record['state'] == 'accepted' and len(self.active) < self.max_concurrent
                and self._attempts.fence_start(dispatch_id)):
            # The dispatcher owns any caller policy. The helper holds the job
            # until an exit or explicit stop, independent of the reply.
            self._launch(dispatch_id, command_spec.argv, cwd, timeout=None)
        return self._attempt_receipt(self._load(dispatch_id))

    def _launch(self, job_id, argv, cwd, *, timeout):
        bound = None
        try:
            self._path(job_id, '.log').touch(exist_ok=False)
            bound = launch_job_bound_process(list(argv), cwd=cwd,
                environment=_bounded_environment(), creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            if is_helper_attempt_id(job_id):
                self._attempts.record_started(job_id)
            self.active[job_id] = bound
            threading.Thread(target=self._watch, args=(job_id, bound, timeout), daemon=True).start()
        except BaseException:
            if bound is not None:
                try:
                    bound.job.terminate_tree()
                finally:
                    bound.job.close()
            self.active.pop(job_id, None)
            raise

    def _drain(self, stream, log, output_lock, errors):
        decoder = codecs.getincrementaldecoder(stream.encoding or 'utf-8')(errors='replace')
        try:
            while True:
                chunk = stream.buffer.read1(8192)
                if not chunk:
                    break
                text = decoder.decode(chunk)
                with output_lock:
                    log.write(text.encode('utf-8'))
            tail = decoder.decode(b'', final=True)
            if tail:
                with output_lock:
                    log.write(tail.encode('utf-8'))
        except Exception:
            errors.append(True)
        finally:
            stream.close()

    def _watch(self, job_id, bound, timeout):
        process, job = bound.process, bound.job
        started = []
        errors = []
        timed_out = False
        tree_ended = False
        try:
            with self._path(job_id, '.log').open('ab', buffering=0) as log:
                output_lock = threading.Lock()
                for stream in (process.stdout, process.stderr):
                    if stream is None:
                        raise RuntimeError('missing output stream')
                    thread = threading.Thread(target=self._drain, args=(stream,log,output_lock,errors), daemon=True)
                    thread.start()
                    started.append(thread)
                try:
                    process.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    job.terminate_tree()
                    process.wait(timeout=5)
                job.terminate_tree()
                tree_ended = job.wait_for_empty(timeout_seconds=5)
                if not tree_ended:
                    raise RuntimeError('process tree did not exit')
                for thread in started:
                    thread.join(timeout=5)
                if any(thread.is_alive() for thread in started) or errors:
                    raise RuntimeError('output drain failed')
        except Exception:
            try:
                job.terminate_tree()
                process.wait(timeout=5)
                if is_helper_attempt_id(job_id) and not tree_ended:
                    tree_ended = job.wait_for_empty(timeout_seconds=5)  # tier-limit-keep: 4 종료 요청 뒤 프로세스 트리 정리 대기(사용자 작업 시간 상한 아님)
            except Exception:
                pass
            failure = True
        else:
            failure = False
        finally:
            job.close()
            with self.lock:
                try:
                    self._finish_job(job_id, process.returncode, timed_out=timed_out,
                                     failure=failure, tree_ended=tree_ended)
                finally:
                    self.active.pop(job_id, None)
                    self._stopping_attempts.discard(job_id)

    def _finish_job(self, job_id, exit_code, *, timed_out, failure, tree_ended):
        state = 'killed' if timed_out else ('failed' if failure or exit_code != 0 else 'done')
        if is_helper_attempt_id(job_id):
            if tree_ended and exit_code is not None:
                if job_id in self._stopping_attempts and exit_code == 1:
                    state = 'killed'
                self._attempts.finish(job_id, state=state, exit_code=exit_code)
            return
        record = self._load(job_id)
        if record['state'] == 'running':
            record['state'] = state
        record['exit_code'] = exit_code
        record['finished_at'] = time.time()
        self._save(record)

    def _observed_state(self, record):
        state = record['state']
        if state == 'starting' or (
            state == 'running' and is_helper_attempt_id(record['job_id'])
            and record['job_id'] not in self.active
        ):
            return 'uncertain'
        return state

    def _attempt_receipt(self, record):
        started = record['started_at']
        return {
            'job_id': record['job_id'], 'state': self._observed_state(record),
            'accepted_at': datetime.fromtimestamp(record['accepted_at'], timezone.utc).isoformat(),
            'started_at': datetime.fromtimestamp(started, timezone.utc).isoformat() if started is not None else None,
        }

    def _status(self, record):
        job_id = record['job_id']
        end = record['finished_at'] or time.time()
        log = self._path(job_id, '.log')
        size = 0 if is_helper_attempt_id(job_id) and not log.exists() else log.stat().st_size
        return {'state':self._observed_state(record), 'exit_code':record['exit_code'],
                'elapsed':max(0, end-(record['started_at'] or end)), 'output_size':size}

    def status(self, job_id):
        with self.lock:
            return self._status(self._load(job_id))

    def output(self, job_id, offset, length):
        if type(offset) is not int or type(length) is not int or offset < 0 or length < 0:
            raise ValueError('offset and length must be non-negative integers')
        with self.lock:
            self._load(job_id)
            log = self._path(job_id, '.log')
            if is_helper_attempt_id(job_id) and not log.exists():
                return ''
            with log.open('rb') as source:
                source.seek(offset)
                return source.read(length).decode('utf-8', errors='replace')

    def kill(self, job_id):
        with self.lock:
            record = self._load(job_id)
            bound = self.active.get(job_id)
            if record['state'] != 'running' or bound is None or bound.process.poll() is not None:
                return False
            if not bound.job.terminate_tree():
                return False
            if is_helper_attempt_id(job_id):
                self._stopping_attempts.add(job_id)
                return True
            record['state'] = 'killed'
            self._save(record)
            return True

    def list(self, job_owner):
        with self.lock:
            results = []
            for path in self.root.glob('job_*.json'):
                try:
                    record = self._load(path.stem)
                    if record['owner'] == job_owner:
                        results.append({'job_id':record['job_id'], 'started_at':datetime.fromtimestamp(record['started_at'],timezone.utc).isoformat(), **self._status(record)})
                except (KeyError, OSError, ValueError, TypeError):
                    continue
            for record in self._attempts.for_owner(job_owner):
                receipt = self._attempt_receipt(record)
                results.append({**receipt, **self._status(record)})
            return sorted(results, key=lambda row: row['started_at'] or row['accepted_at'])


# Compatibility: the remote backend is shared with the COM2 executor.
from padiem_ai_core.pc_background import RemoteBackgroundJobs
