import { appendFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { resolve } from 'node:path';

// CGI(Chat 전용 자체 실행기) 우선 배정 — lovetree 저장소의 pick-runners 방식을 Chat에 맞춘 것.
// 온라인 CGI 대수 × 2 에서 이미 CGI에 걸린 잡을 뺀 몫만큼 이번 실행을 CGI로 보낸다.
// 조회가 실패하거나 어떤 이유로든 CGI를 쓸 수 없으면 전부 GitHub 호스트 실행기로 돌아간다.
// 필수 검사를 빼지 않는다: 이 스크립트는 runs-on 라벨만 정하고, 잡 자체는 그대로 돈다.

export const CGI_LABELS = Object.freeze(['self-hosted', 'Linux', 'X64', 'padiem-com2-ci', 'cgi']);
const RUNNER_PREFIX = 'CGI-PADIEM-CI';
const BACKLOG_LABEL = 'padiem-com2-ci';
const EVENTS = Object.freeze(['pull_request', 'push', 'workflow_dispatch', 'schedule', 'merge_group']);
const ACTIVE_JOB_STATUSES = Object.freeze(['queued', 'in_progress', 'waiting', 'pending', 'requested']);
const BACKLOG_MAX_RUNS = 150;
const BACKLOG_PARALLEL = 8;
const GITHUB_CONCURRENCY = 20;
const CGI_CONCURRENCY = 4;
const REPOSITORY = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;

export function onlineCGIRunners(response, prefix = RUNNER_PREFIX) {
  if (!response || !Array.isArray(response.runners)) throw new Error('실행기 응답 오류');
  return response.runners.filter(r =>
    typeof r?.name === 'string' && r.name.startsWith(prefix) && r.status === 'online').length;
}

export function countLabelBacklog(jobs, label) {
  if (!Array.isArray(jobs)) throw new Error('잡 응답 오류');
  return jobs.filter(job =>
    typeof job?.status === 'string' && ACTIVE_JOB_STATUSES.includes(job.status) &&
    Array.isArray(job?.labels) && job.labels.includes(label)).length;
}

export function cgiAllowance(online, backlog) {
  const count = Number.isSafeInteger(online) && online > 0 ? online : 0;
  const used = Number.isSafeInteger(backlog) && backlog > 0 ? backlog : 0;
  return Math.max(0, count * 2 - used);
}

export function estimateWaitSeconds(jobs, concurrency, avgSeconds) {
  const count = Number.isSafeInteger(jobs) && jobs > 0 ? jobs : 0;
  const conc = concurrency > 0 ? concurrency : 1;
  const avg = avgSeconds > 0 ? avgSeconds : 0;
  return count / conc * avg;
}

// GitHub 쪽 대기(호스트 잡 수 ÷ 동시 약 20 × 평균)가 CGI 쪽 대기보다 길면,
// 그 차이만큼 CGI 몫을 늘린다. CGI 평균 실측이 아직 없으므로 호출 측은 호스트 평균을 넘긴다.
export function compareQueues({ cgiBacklog, githubBacklog, cgiAvgSeconds, githubAvgSeconds }) {
  const cgiWait = estimateWaitSeconds(cgiBacklog, CGI_CONCURRENCY, cgiAvgSeconds);
  const githubWait = estimateWaitSeconds(githubBacklog, GITHUB_CONCURRENCY, githubAvgSeconds);
  let extra = 0;
  if (cgiAvgSeconds > 0 && cgiWait < githubWait) {
    extra = Math.max(0, Math.floor(githubWait * CGI_CONCURRENCY / cgiAvgSeconds) - Math.max(0, cgiBacklog));
  }
  return { cgiWait, githubWait, extra };
}

function cgiBlocked(env) {
  if (env.USE_CGI_RUNNER !== '1') return 'CGI 선택 꺼짐';
  if (!EVENTS.includes(env.GITHUB_EVENT_NAME) ||
      !REPOSITORY.test(env.GITHUB_REPOSITORY || '') ||
      (env.GITHUB_EVENT_NAME === 'pull_request' && env.HEAD_REPO !== env.GITHUB_REPOSITORY)) {
    return '같은 저장소 PR 아님';
  }
  if (!env.RUNNER_PICKER_TOKEN) return '조회 토큰 없음';
  return '';
}

async function apiJSON(url, token, fetcher, what) {
  const response = await fetcher(url, {
    headers: {
      Accept: 'application/vnd.github+json',
      Authorization: `Bearer ${token}`,
      'X-GitHub-Api-Version': '2022-11-28'
    },
    signal: AbortSignal.timeout(8000)
  });
  if (!response?.ok) throw new Error(what + ' 호출 실패');
  const data = await response.json();
  if (!data || typeof data !== 'object') throw new Error(what + ' 응답 오류');
  return data;
}

async function fetchRunnerCounts(repo, token, fetcher) {
  let page = 1, online = 0, checked = 0;
  for (; page <= 20; page++) {
    const data = await apiJSON(`https://api.github.com/repos/${repo}/actions/runners?per_page=100&page=${page}`, token, fetcher, '실행기 API');
    if (!Array.isArray(data.runners)) throw new Error('실행기 응답 오류');
    online += onlineCGIRunners(data);
    checked += data.runners.length;
    if (data.runners.length < 100 || (Number.isInteger(data.total_count) && checked >= data.total_count)) return { online };
  }
  throw new Error('실행기 목록 전체 조회 실패');
}

async function fetchBacklogs(repo, token, fetcher, hostedLabel) {
  const runs = new Map();
  outer:
  for (const status of ACTIVE_JOB_STATUSES) {
    for (let page = 1; page <= 10; page++) {
      const data = await apiJSON(`https://api.github.com/repos/${repo}/actions/runs?status=${status}&per_page=100&page=${page}`, token, fetcher, '실행 조회 API');
      if (!Array.isArray(data.workflow_runs)) throw new Error('실행 응답 오류');
      for (const run of data.workflow_runs) if (Number.isSafeInteger(run?.id)) runs.set(run.id, run);
      if (data.workflow_runs.length < 100) break;
      if (runs.size >= BACKLOG_MAX_RUNS) break outer;
    }
  }
  const ids = [...runs.keys()];
  let cgi = 0, github = 0;
  for (let at = 0; at < ids.length; at += BACKLOG_PARALLEL) {
    const batch = ids.slice(at, at + BACKLOG_PARALLEL);
    const counts = await Promise.all(batch.map(async id => {
      let pair = [0, 0];
      for (let page = 1; page <= 5; page++) {
        const data = await apiJSON(`https://api.github.com/repos/${repo}/actions/runs/${id}/jobs?filter=latest&per_page=100&page=${page}`, token, fetcher, '잡 조회 API');
        if (!Array.isArray(data.jobs)) throw new Error('잡 응답 오류');
        pair = [pair[0] + countLabelBacklog(data.jobs, BACKLOG_LABEL),
                pair[1] + countLabelBacklog(data.jobs, hostedLabel)];
        if (data.jobs.length < 100) break;
      }
      return pair;
    }));
    cgi += counts.reduce((a, [c]) => a + c, 0);
    github += counts.reduce((a, [, g]) => a + g, 0);
  }
  return { cgi, github };
}

export async function pickRunner(env = process.env, fetcher = fetch) {
  const hostedLabel = env.HOSTED_LABEL || 'ubuntu-latest';
  const hostedAvg = Number(env.HOSTED_AVG_SECONDS) || 0;
  const cgiAvg = Number(env.CGI_AVG_SECONDS) || hostedAvg;
  let online = 0, backlog = 0, githubBacklog = 0, allowance = 0;
  let cgiWait = 0, githubWait = 0, extra = 0;
  let reason = cgiBlocked(env);
  if (!reason) {
    try {
      online = (await fetchRunnerCounts(env.GITHUB_REPOSITORY, env.RUNNER_PICKER_TOKEN, fetcher)).online;
      if (!online) reason = '온라인 CGI 없음';
      else {
        ({ cgi: backlog, github: githubBacklog } = await fetchBacklogs(env.GITHUB_REPOSITORY, env.RUNNER_PICKER_TOKEN, fetcher, hostedLabel));
        ({ cgiWait, githubWait, extra } = compareQueues({
          cgiBacklog: backlog, githubBacklog, cgiAvgSeconds: cgiAvg, githubAvgSeconds: hostedAvg
        }));
        allowance = cgiAllowance(online, backlog) + extra;
        reason = extra > 0 ? 'GitHub 대기가 길어 CGI 몫을 늘린다'
          : allowance > 0 ? 'CGI 몫 배정' : 'CGI 몫 꽉 참';
      }
    } catch {
      online = 0; backlog = 0; githubBacklog = 0; allowance = 0; cgiWait = 0; githubWait = 0; extra = 0;
      reason = '실행기 조회 실패';
    }
  }
  return {
    reason, available: online, backlog, githubBacklog, allowance,
    capacity: online * 2, cgiWait, githubWait, extra,
    labels: [...(allowance > 0 ? CGI_LABELS : [hostedLabel])]
  };
}

export function githubOutputs(plan) {
  return [
    `labels=${JSON.stringify(plan.labels)}`,
    `available=${plan.available}`,
    `allowance=${plan.allowance}`,
    `reason=${plan.reason}`
  ].join('\n') + '\n';
}

export function githubSummary(plan) {
  const cgi = Math.round(plan.cgiWait ?? 0), github = Math.round(plan.githubWait ?? 0);
  return [
    '## CGI 실행기 고르기',
    '',
    `- 판정: ${plan.reason}`,
    `- 온라인 CGI 실행기: ${plan.available} (맡을 수 있는 양 ${plan.capacity ?? 0})`,
    `- CGI에 걸린 잡: ${plan.backlog ?? 0} · GitHub에 걸린 잡: ${plan.githubBacklog ?? 0} — CGI 몫: ${plan.allowance ?? 0}${(plan.extra ?? 0) > 0 ? `(늘린 몫 +${plan.extra} 포함)` : ''}`,
    `- 기다림 비교: CGI 약 ${cgi}초 · GitHub 약 ${github}초`,
    `- 실행기: ${plan.labels.includes('cgi') ? 'CGI 자체 실행기' : 'GitHub 호스트 실행기'}`
  ].join('\n') + '\n';
}

const isMain = Boolean(process.argv[1]) && fileURLToPath(import.meta.url) === resolve(process.argv[1]);
if (isMain) {
  const plan = await pickRunner();
  if (process.env.GITHUB_OUTPUT) appendFileSync(process.env.GITHUB_OUTPUT, githubOutputs(plan));
  if (process.env.GITHUB_STEP_SUMMARY) appendFileSync(process.env.GITHUB_STEP_SUMMARY, githubSummary(plan));
  console.log('실행기 판정: ' + plan.reason + ', CGI ' + plan.available + '자리 → ' + plan.labels.join(','));
}
