# mesh-health

컴2의 `padiem-mesh-health.timer`가 1분마다 돌리는 메시 점검이다. 서버에만 있던 스크립트를 저장소로
옮기고, "포트는 열렸는데 답이 없음"을 더했다. 새 타이머나 감시 프로그램은 없다.

| 파일 | 서버의 자리 |
|---|---|
| `health.sh` | `/opt/padiem/bin/health.sh` |
| `padiem-mesh-health.service`, `.timer` | `/etc/systemd/system/` |

기록은 `/opt/padiem/health.log`에 한 번에 한 줄, 5000줄까지 남는다.

| `mc=` | 뜻 | 하는 일 |
|---|---|---|
| `OK` | 답이 온다(오류 화면도 답이다) | 없음 |
| `INACTIVE` | 서비스가 켜져 있지 않다 | 기록만 |
| `PORT_DOWN` | 켜져 있는데 포트가 닫혀 있다 | `systemctl restart` |
| `NO_ANSWER` | 포트는 열렸는데 HTTP 답이 없다 | 아래 |
| `CHECK_FAILED` | 점검 자체를 하지 못했다 | 기록만 |

`NO_ANSWER` 줄에는 `fails=<연달아 몇 번>`(3은 3번 이상)과 `action=`이 붙는다. 세 조건이 모두 맞으면 프로세스를
강제로 끝내고, systemd가 10초 뒤 다시 띄운다.

1. 연달아 3번
2. 뜬 지 2분이 넘음
3. 최근 1시간에 이 점검이 다시 띄운 것이 3번 미만(`PORT_DOWN` 포함)

실제로 끝내는 것은 `MESH_HEALTH_RESTART_NO_ANSWER=on`일 때만이다. 기본은 `action=WOULD_KILL`로
기록만 한다. 나머지 `action` 값은 `health.sh` 맨 위에 있다.

## 설치

```bash
sudo bash deploy/host-com2/mesh-health/install.sh            # 미리 보기
diff /opt/padiem/bin/health.sh deploy/host-com2/mesh-health/health.sh
sudo bash deploy/host-com2/mesh-health/install.sh --apply
```

- 서버에 있던 스크립트는 `/opt/padiem/bin/health.sh.bak`으로 남는다.
- 서버에 이미 있는 서비스·타이머 파일은 덮어쓰지 않는다. 저장소 것과 다르면 `KEPT_DIFFERS`로
  알린다.
- 서비스를 시작하거나 다시 띄우지 않는다. 다음 1분부터 새 스크립트가 돈다.

## 켜기

기록에 `action=WOULD_KILL`이 잘못 나오지 않는지 먼저 본다.

```bash
grep -c 'mc=NO_ANSWER' /opt/padiem/health.log
sudo systemctl edit padiem-mesh-health.service
#   [Service]
#   Environment=MESH_HEALTH_RESTART_NO_ANSWER=on
systemctl show -p Environment padiem-mesh-health.service
```

## 되돌리기

```bash
sudo systemctl edit padiem-mesh-health.service       # 스위치만: on 을 off 로 바꾼다
sudo cp -p /opt/padiem/bin/health.sh.bak /opt/padiem/bin/health.sh   # 옛 스크립트로
```
