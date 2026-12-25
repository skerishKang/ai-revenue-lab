# offsite-backup

COM2의 백업을 하루 한 번 암호화해 바깥 저장소(R2)에 올리는 도구다. 대상 목록은
`offsite_sources.py`, 동작 설명은 `offsite.py` 맨 위에 있다. 이 문서는 `mesh` 대상만 다룬다.

## mesh: MeshCentral 서버의 신원

서버 열쇠를 잃으면 연결된 모든 PC에 프로그램을 다시 설치해야 한다. 그래서 다시 만들 수 없는
것만 넣는다.

| 넣는다 | 넣지 않는다 |
|---|---|
| `config.json`, `*.crt`, `*.key`, `meshcentral.db` | events·stats·power DB, 그 밖의 모든 파일 |

- `OFFSITE_MESH_BACKUP=on`일 때만 한다. 기본은 꺼짐이고, 꺼져 있으면 다른 대상의 동작과 출력이
  그대로다.
- 다른 대상이 모두 끝난 뒤에 한다. 실패하면 `mesh` 줄 하나만 `FAIL`이다. 다른 대상은 이미 올라가
  있고, 실행 전체의 종료 코드는 3이 된다.
- 묶음은 메모리에서 만들어 바로 암호화한다. 암호화하지 않은 묶음은 디스크에 쓰지 않는다.
- 기록에는 상태, 까닭 코드, 크기, 해시만 남는다. 파일 내용은 남지 않는다.
- 암호화, 올린 뒤 다시 읽어 확인, 일간 7개·주간 4개 보관은 다른 대상과 같다.

### 서버가 도는 중에 복사해도 되는 까닭

주 DB는 한 줄에 문서 하나를 끝에 덧붙이는 파일이다. 정리할 때는 옆에 새 파일을 다 쓴 뒤 이름을
바꾼다. 그래서 한 번 연 파일을 끝까지 읽으면 늘 어느 한 시점의 상태다. 어긋날 수 있는 것은 막
덧붙이고 있던 마지막 줄뿐이다. 도구는 모든 줄이 읽히는지, 마지막 줄이 끝났는지, 서버가 처음 뜰
때 만드는 문서가 있는지 확인하고, 아니면 한 번 더 읽는다. 그래도 아니면 `FAIL`이다.

### 실패로 적는 경우

| 까닭 | 뜻 |
|---|---|
| `mesh_file_missing:<이름>` | 설정, 주 DB, 서버 열쇠·인증서 가운데 하나가 없다 |
| `mesh_file_empty:<이름>` | 파일이 비어 있다 |
| `mesh_file_not_pem:<이름>` | 열쇠나 인증서의 모양이 아니다 |
| `mesh_db_torn`, `mesh_db_unreadable` | 주 DB를 끝까지 읽을 수 없다. DB 암호화(`dbEncryptKey`)를 쓰는 서버도 여기에 걸린다 |
| `mesh_config_unreadable` | `config.json`을 읽을 수 없다 |
| `mesh_data_unreadable` | 자료 폴더가 없거나 열 수 없다 |

### 켜기

```bash
sudo bash deploy/host-com2/offsite-backup/install.sh --apply
# /etc/padiem/offsite-backup.env 에 한 줄을 넣는다: OFFSITE_MESH_BACKUP=on
sudo systemctl start padiem-offsite-backup.service
sudo journalctl -u padiem-offsite-backup.service -n 20 -o cat   # OFFSITE_SERVICE=mesh STATUS=OK
```

끄려면 그 줄을 `off`로 바꾼다. 이미 올라간 사본은 그대로 남는다.

### 되돌리기

아래 명령은 도구를 서비스와 같은 설정으로 한 번 돌린다. `<날짜>`는 `20261102` 같은 UTC 날짜다.

```bash
offsite() {
  sudo systemd-run --pipe --wait --collect -p EnvironmentFile=/etc/padiem/offsite-backup.env \
    /opt/padiem/offsite-backup/venv/bin/python /opt/padiem/offsite-backup/offsite.py "$@"
}
```

1. 사본을 고르고, 아무것도 쓰지 않은 채 풀리는지 확인한다.

   ```bash
   offsite list --service mesh
   offsite restore --service mesh --date <날짜>          # OFFSITE_RESTORE=PASS ... target=-
   ```

2. 새 폴더에 푼다. 폴더가 비어 있지 않으면 거부하므로 도는 자료 폴더를 덮어쓸 수 없다.

   ```bash
   offsite restore --service mesh --date <날짜> --target /opt/padiem/meshcentral-data.restored
   sudo chown -R padiem-mesh: /opt/padiem/meshcentral-data.restored
   ```

3. 메시를 멈추고 폴더를 바꾼 뒤 다시 띄운다. 이때 PC 연결이 잠깐 끊긴다.

   ```bash
   sudo systemctl stop padiem-meshcentral.service
   sudo mv /opt/padiem/meshcentral-data /opt/padiem/meshcentral-data.before
   sudo mv /opt/padiem/meshcentral-data.restored /opt/padiem/meshcentral-data
   sudo systemctl start padiem-meshcentral.service
   ```

4. PC들이 다시 붙는지 본다. 같은 서버 열쇠이므로 다시 설치하지 않는다. 지난 이벤트·통계·전원
   기록은 사본에 없어서 빈 상태로 시작한다.
5. 잘못됐으면 메시를 멈추고 3의 두 폴더 이름을 거꾸로 바꾼 뒤 다시 띄운다.
6. 끝나면 `meshcentral-data.before`와 남은 복원 폴더를 정리한다. 서버 열쇠가 그대로 들어 있다.

다른 대상과 달리 `--replace`는 받지 않는다. 암호를 푸는 열쇠(`/etc/padiem/offsite-backup.key`)는
이 백업에 들어 있지 않다. 그 열쇠의 사본을 다른 곳에 따로 보관하지 않으면 컴퓨터를 통째로 잃었을 때
풀 수 없다.
