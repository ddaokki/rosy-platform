# Fleet 운행 중 429와 취소 복구 조사

기준은 `fix/fleet-drive-robustness`의 HEAD `116e682a4f2f03c9c175ac1a0ee35517de61f673`와 미커밋 변경이다. 실물 로그는 사용자 제공 발췌만 사용했다. 서버·로봇 접속, pytest, commit/push는 하지 않았다. 아래 횟수는 코드 주기로 계산한 부하이며 실물 측정값이 아니다. 조회 당시 로컬 `origin/main` ref는 `428549c77b`였고 기준 HEAD는 바꾸지 않았다.

## 제한과 요청량

CORE의 제한은 `/robot/state`나 `/trip-lease` 자체보다 **등록 TLS가 매 요청 앞에서 읽는 공개 신원**에서 발생할 수 있다.

- `middleware/core/api/core_api_web/api/peer_pairing/receiver_routes.py:68,150`: `GET /api/v1/auth/peer-pairing/identity`, 출처는 `request.client.host`.
- 같은 폴더 `receiver_service.py:100,227`: 로봇 CORE 인스턴스 안에서 `identity:<출처 IP>`별 60초 슬라이딩 창, 300회. challenge/session proof는 별도 `proof:<출처 IP>` 창 30회. 토큰·Fleet 화면·하위 API별 bucket이 아니다. NAT 뒤 호출자도 같은 출처로 합쳐질 수 있다.
- `receiver_routes.py:155`: 429와 `Retry-After: 60`, `detail.retry_after_s: 60`. 실제 가장 오래된 슬롯의 잔여 시간보다 길 수 있다.
- `operations/fleet/fleet/server/auth/enrollment_tls.py:305,313,344`: 자격을 보내는 요청마다 신원을 새로 확인한다. 429 뒤 같은 목적지의 일반 요청은 로컬 유예 응답을 받는다. stop/cancel은 유예 중에도 새 probe를 하지만 CORE가 거절하면 역시 429다. 이 보안 검증은 수정하지 않았다.

한 로봇, 빠른 응답, 0.5초 trip tick, 건강한 localization, 해당 기능 활성화 조건의 요청량은 다음과 같다. 공유 성공 시나리오를 계산했으므로 모든 폴러의 독립 실행 상한은 아니다.

| 호출 | 기존 회/분 | 수정 뒤 회/분 | 근거 |
|---|---:|---:|---|
| trip lease PUT (TTL 8초) | 120 | 약 20 | `fleet/traffic/trip_lease.py:112` — ttl/3, 0.5초 tick에서는 약 3초 간격 |
| trip map pose / junction / 일반 state | 약 120 | 약 120 | `server/trips/trip_runner.py:490`, `server/pose/map_pose_service.py:296` — 기존 0.45초 공유·read-number fence 유지 |
| lane authority POST | 최대 120 | 최대 120 | `fleet/traffic/trip_authority.py:109` |
| free goal lease POST | 최대 120 | 최대 120 | `server/trips/trip_steps.py:84`, `server/goal_lease.py:567` — lane authority와 일반적으로 다른 leg |
| 콘솔 snapshot + localization state | 공유되면 위 state에 포함 | 동일 | `server/console/console_routes.py:72`, `console.py:295`, `pose/localization_service.py:37,75`; 위상·after fence 때문에 추가 read 가능 |
| precision SLAM pose state | 공유를 우회해 최대 120 추가 | 같은 tick state와 공유 | `server/bootstrap/role_builders.py:344`; 정지 후 증거는 계속 직접 읽음 |
| 콘솔 power / motor health | 각각 최대 60 | 동일 | `server/console/console_routes.py:162,165,183` — 표시 캐시 각각 1초 |
| 콘솔 capabilities | 최대 12 | 동일 | `server/console/console_view.py:58` — 표시 캐시 5초 |
| localization/request | 평상시 0, lane-return 중 최대 120 | 동일 | `server/pose/localization_pose_helpers.py:52,57`; unlocalized에서는 mission/candidates 조회도 추가 |

신원 probe가 필요한 위 구성의 **기본 trip만 120+120+120=360회/분 > 300**, 콘솔 health/capabilities까지 활발하면 **약 492회/분**이다. 따라서 외부 호출자가 없어도 Fleet 자신이 한도를 넘길 수 있다. 수정 뒤 기본 trip은 **20+120+120≈260회/분**이지만 콘솔까지 포함하면 **약 392회/분**으로 여전히 초과할 수 있다. 시작·종료·run readback·signal advice·추가 폴러는 별도다. 실제 당일 횟수·각 재시작 원인·일시적인 응답 지연은 발췌 로그만으로 확정할 수 없다.

## 429 처리와 수정

- 기존 trip lease 갱신은 500 이상만 일시 실패로 두고 429를 즉시 `lose` → `stopped/lease_lost`로 보냈다(`fleet/traffic/trip_lease.py`, 기준 HEAD 128행). 이제 Retry-After 또는 0.25→0.5→1→2초 백오프로 다음 period에 재시도한다. 마지막 확인 시각은 실패 때 갱신하지 않는다. 호출도 남은 TTL 안으로 제한하며, 확인된 TTL 만료·404·409·`renewed:false`는 계속 정지한다.
- 기존 goal lease는 403/409 외 실패를 기록하고 다음 tick에 다시 갱신했다(`server/goal_lease.py:567`). 429 자체로 lease 행을 없애지는 않지만, 반복 거절이 계속되면 CORE가 실제 goal lease를 만료시킨다. 이 safety 파일의 재시도 주기/Retry-After 처리는 수정하지 않았다.
- 일반 `map_pose`는 이미 429를 `_unread`로 표시한다(`server/trips/trip_runner.py:490`). precision pose는 오류를 `None`으로 삼켜 pose 정지로 이어졌다. precision 폴링을 기존 numbered shared state에 연결하고, 보유 lease가 있는 trip은 429를 기존 `link_wait`로 보낸다. 이때 새 목표·authority 확장은 중단하고 복귀에는 새 상태와 갱신 증거가 필요하다(`server/trip_progress/trip_progress.py:95,209`, `server/trip_checks/trip_admission.py:295`).
- `RobotApiError.retry_after_s`에 초/HTTP-date 헤더와 본문 fallback을 보존한다(`swarm/api/ports.py:13`, `swarm/transport_helpers.py:20`). shared state는 429 실패의 재시도 시각도 공유한다. 실패 후 성공 캐시를 버리고, client/세대 변경 시 이전 유예를 사용하지 않는다. 오래된 pose의 시간·유효기간을 늘리지 않는다.

## 재시작 의존 상태와 기존 복구 경로

| 상태와 남는 이유 | 기존 cancel의 한계 / 이번 처리 |
|---|---|
| 닫힌 trip의 `detail.stop_sent=False`/error → 다음 start의 `TRIP_ROBOT_BUSY` (`server/trips/trip_runner.py:198`) | 기존 `cancel`은 canceled 행을 그대로 반환하고 `cancel_robot`은 open 행만 처리했다. 이제 동일 trip cancel은 미확인 halt를 재시도하고, 로봇 cancel/cancel-all의 trip guard도 메모리에 남은 closed trip을 재시도한다(`:309,329,444`). journal-only failed 행도 trip cancel로 재시도 가능하다. 확인 없이 플래그를 지우지 않는다. |
| `_unconfirmed_align_stops` → `prior_align_stop_unconfirmed` (`trip_runner.py:202,377`) | 로봇 cancel에서도 기존 `halt_aligning`을 호출한다. 늦은 POST 결과가 불명인 `_align_outcome_unknown`은 DELETE만으로 해제하지 않는다. 기존 safety-gate 정지 경로의 확인된 E-stop 증거가 필요하다(`server/sitemap/pipeline_gate_routes.py:185`). |
| `pending_handoffs` → `TRIP_ROBOT_BUSY` (`server/trips/trip_halts.py:121,129`) | 취소 응답만으로 지우지 않고 exact handoff/run 정지 확인을 주기적으로 재시도한다. 정상 readback으로 해제되는 기존 경로 유지. |
| `_goal_busy`, goal lease `pending`, `_pinky_dispatch_sending` | 전송/배차가 실제 await 중이면 busy이며 각 소유자의 finally에서 해제된다(`server/console/traffic_arbitration.py:140`, `server/goal_lease.py:515`, `server/sitemap/pipeline_pinky_dispatch.py`). 시간 경과만으로 새 dispatch를 허용하지 않았다. |
| Pinky `SENDING/SENT` + cancel 미확인 → `ROBOT_DISPATCH_IN_FLIGHT` (`pipeline_pinky_dispatch.py:151,268,456`) | 기존 cancel_task/dispatch_tick이 cancel_requested 행을 재정지하고 trip 결과를 정산한다. 위 반복 trip cancel 수정으로 실패 응답을 계속 재사용하는 길을 줄였다. dispatcher가 꺼져 있으면 trip 관련 자동 재시도도 멈춘다. 기존 명시 cancel은 유지한다. |
| job lease / durable mission·charge claim → `TRIP_ROBOT_BUSY` (`server/trips/trip_guard.py:37`) | cancel은 job을 HOLD로 만들며 claim을 임의 삭제하지 않는다. 해당 job의 기존 취소/종료 경로로 소유권을 정산해야 한다. restart도 durable claim을 지우지 않는다. |
| dispatch latch (`server/ledger/task_dispatch_control.py:88,122`) | cancel-all은 원래 latch 해제 API가 아니다. 기존 `POST /api/fleet/dispatch/rearm`은 최신 generation·미확인 claim/stop 해소 후에만 열린다(`server/ledger/task_dispatch_routes.py:189`). 재시작 또한 자동 재허가가 아니다. |
| named-stop custody (`server/goal_lease.py:260,346`) | exact run 정지 관측으로 자동 정산하거나 기존 `POST /api/fleet/robots/{robot_id}/named-stop-custody/release`에서 정지 증거/명시한 물리 격리를 검사한다. cancel 회신만으로 지우지 않는다. |
| **`_uncertain_motion` 영구 잔류** (`server/goal_lease.py:83,113,456`, `server/peer_motion_wire.py:18`) | timeout·요청 취소·5xx가 추가한다(`swarm/transport.py:120`). 이후 prepared named-stop 발행과 stationary peer proof가 막힐 수 있다. 검색한 코드에는 discard/clear가 없고 cancel/cancel-all/운영자 custody 해제도 이 set을 지우지 않는다. **소유 파일이 D-430 safety이므로 수정하지 않았다.** 단순 timeout 해제는 늦은 실제 전송을 숨긴다. 기존 정지 증거와 결합한 정산에 독립 safety 검토가 필요하다. |

## 남은 계약·검증

**전체 요청량을 300회/분 아래로 보장하는 수정은 남아 있다.** CORE 신원 검증을 생략하거나 배터리 증거 신선도·동작 freshness fence를 늘리지 않았다. 보호된 갱신 경로의 주기·우선순위 변경은 safety 검토가 필요하다. 같은 권한과 freshness를 유지하는 묶음 조회/신원 증명 재사용이 필요하다면 **새 계약 필요(ADR 대상)**이며 이 작업에서는 만들지 않았다. lease 없는 legacy trip의 기존 정지/거절 동작도 유지했다.

실행 확인: 변경 Python 전체 `py_compile.compile(..., doraise=True)` 성공, 저장소 `.venv/bin/python`으로 제품 모듈 6개 import 성공, `git diff --check` 성공. 기본 `python` 명령은 없고 시스템 `python3`에는 pydantic이 없어 import 확인은 기존 가상환경으로 수행했다. pytest와 테스트 함수는 실행하지 않았다. runtime/실물 해결이나 성능 개선 실측을 주장하지 않는다.

미실행 시험: 새 `operations/fleet/test/test_drive_robustness.py`, 수정한 `test_trip_lease.py`, `test_trip_job_lease.py`; 관련 회귀 `test_transport.py`, `test_enrolled_tls.py`, `test_map_pose_service.py`, `test_map_pose_scope.py`, `test_trip_runner.py`, `test_trip_runner_part2.py`, `test_trip_nav2_route.py`, `test_job_trip_steps.py`, `test_pinky_task_dispatch.py` 및 Fleet 전체. 새 시험은 헤더 파싱·429 백오프/TTL·공유 조회/fence·반복 cancel·정렬 stop·precision link_wait를 고정한다. 실행 증거가 없으므로 compound의 확정 해결 교훈은 추가하지 않았다.

변경 파일: `operations/fleet/fleet/{swarm/api/ports.py,swarm/transport_helpers.py,traffic/trip_lease.py,server/bootstrap/role_builders.py,server/pose/map_pose_service.py,server/trip_progress/trip_progress.py,server/trips/named_stop_map_pose.py,server/trips/trip_runner.py,server/trips/trip_steps.py}`, 시험 3개, `operations/fleet/logs.md`, 이 보고서와 `docs/logs.md`. safety_modules·safety_anchors 소유 파일과 CORE는 수정하지 않았다. gate·공개 API 추가 없음.
