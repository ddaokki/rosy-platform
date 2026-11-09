## D-998 공급암 뒤 Pinky 출발은 판정 성공으로 자동으로 하고, 사람은 비상정지·취소를 맡는다

**Status:** Proposed (2026-11-09, 사용자 결정 「Pinky 출발 Enter를 없애고 진짜 자동화처럼, 비상정지만 잘 보이게」). 최종 승인은 관제 담당(장원종)이 한다. 승인 전에는 「승인·관측·물리 검증 상세설계」의 사람 확인 규칙이 그대로다. 이 문서는 Rosy 코드·API·스키마·safety 경로를 바꾸지 않는다.

**관련:** D-865(정책 승인) · D-797 §4·§5(실물 인계 장벽·`camera_item_pose`) · D-977(부분 Accepted, `device_trial` 팔 이송의 운영자 확인 `operator_attested`) · D-2 · Confluence SP 「승인·관측·물리 검증 상세설계 — 실행 허가와 업무 완료」(page 8585499) · Jira KAN-61

### Context

- 지금 규칙: 상세설계의 「공급암 S 이후 Pinky 출발」은 S 퇴피를 사람이 확인한 뒤 출발한다. 같은 문서는 대기 자세 도달·그리퍼 OPEN만으로 퇴피를 확정하지 않는다.
- 지금 도구(Rosy 밖 `omx-imitation-learning` 저장소):
  - 성공 판정기 `scripts/omx_judge_live.py`는 정책 실행·텔레옵의 시도마다 `success`·`failure`·`unknown`을 낸다. 판정 규칙은 그 저장소의 `docs/judge.md`다.
  - 출발 스크립트 `scripts/omx_pinky_go.py`(브랜치 `feat/kan-61-fleet-go`, 커밋 43836e9)는 다음 순서로 움직인다.
    1. 판정 성공을 받는다.
    2. Fleet 현장 규칙 판정 `POST /api/fleet/site-rules/judge`로 갈 곳(야적장·충전 구역)을 추천받는다.
    3. 사람이 Enter를 누른다.
    4. 그 사람의 operator 로그인으로 `POST /api/fleet/robots/{id}/goal`을 보낸다.
    5. Ctrl+C를 누르면 `POST /api/fleet/robots/{id}/cancel`을 보낸다.
- Rosy에는 판정 결과를 Fleet이 받는 계약이 없다. D-797 §4·§5의 카메라 증거는 아직 구현되지 않았다. D-977(부분 Accepted)의 `operator_attested`는 `device_trial` 팔 이송의 기명 운영자 확인 기록이라 Pinky 출발에는 쓰지 않는다.
- D-865는 사람이 정한 범위 안에서 `one_person`(drive-only) Mission·Cell Job을 자동 승인하는 길을 열었다. 하지만 operator goal은 그 범위가 아니다. D-865 결정 1은 자동 승인의 주체를 Fleet 정책으로 두고 업무 앱이 자기 제안을 스스로 승인하지 못하게 한다. 결정 6은 자동 승인을 정책 principal로 기록하게 한다.
- 사용자 결정(2026-11-09): 판정 성공 뒤 Pinky 출발에서 사람의 Enter를 없앤다. 출발은 자동으로 하고, 비상정지만 잘 보이게 한다. 최종 승인은 관제 담당이 한다.

### Alternatives

| 대안 | 판단 |
|---|---|
| 지금처럼 사람이 Enter로 출발을 정한다 | 사용자가 없애기로 했다. 셀마다 사람이 붙어 있어야 해서 자동 운영 시험이 안 된다 |
| Fleet이 판정 근거를 직접 받고 D-865 정책 승인으로 출발한다 | 맞는 최종 모양이다. 하지만 판정 결과를 받는 계약(관측 producer·API·스키마)과 코드가 없어 지금 할 수 없다. 별도 ADR로 연다 |
| 셀 쪽 스크립트가 operator 세션 안에서 판정 성공에 goal을 자동으로 보내고, 사람은 비상정지·취소를 맡는다 | 기존 공개 API만 쓴다. Fleet의 admission·정지 경로는 그대로다. 1차로 채택한다 |

### Decision

1. **출발 근거.** 출발 근거는 판정기의 `success` 하나뿐이다. `failure`·`unknown`이면 출발하지 않는다. 판정 성공에는 두 조건이 모두 필요하다.
   - 카메라로 본 물체 이동: 컨테이너가 Pinky 위에서 사라지고 목표 영역에 새로 놓였다.
   - 팔 복귀: 정책 실행이면 안전 계층이 팔로워를 안전 자세로 접은 뒤에 판정한다. 텔레옵이면 관절이 안전 자세 허용오차 안에 있어야 한다.

   그래서 상세설계의 「대기 자세·그리퍼 OPEN만으로 퇴피 확정 금지」는 유지된다.
2. **목적지.** Fleet 현장 규칙 판정이 추천한 정차점으로만 간다. 추천이 없으면 출발하지 않고 이유를 크게 알린다. 추천이 없는 경우는 빈 충전 칸 없음, 배터리 모름, 로봇 오프라인 같은 때다. 자동 흐름은 사람이 고르던 다른 정차점을 대신 고르지 않는다.
3. **사람의 역할.** 사람 확인(Enter) 대신 두 가지를 맡는다.
   - (a) **자동 세션 시작이 승인 범위다.** 기명 operator가 로그인하고 대상 로봇, 두 정차점, 선택 상한(출발 횟수)을 정해 세션을 연다. 세션을 연 사람이 그 세션에서 나간 goal을 책임진다.
   - (b) **비상정지·취소.**
     - 출발 직전에 짧은 경고를 띄운다. 기본 3초이고, 아무것도 누를 필요가 없다. 이 동안 Ctrl+C를 누르면 이번 출발을 취소한다.
     - 주행 중 Ctrl+C는 Fleet cancel을 보낸다.
     - 관제 콘솔 「정지」와 로봇 전원은 언제나 쓸 수 있다.
     - 비상정지 안내는 세션 시작, 출발 경고, 주행 추적 때 늘 크게 보인다.
4. **기록과 승인 주체.** goal은 기존 operator goal 계약대로 세션을 연 operator 계정으로 Fleet에 남는다. 새 API·필드는 만들지 않는다. 이것은 D-865와 두 가지가 다르다. 출발을 정하는 주체가 Fleet 정책이 아니라 셀 쪽 스크립트다(결정 1). 기록이 정책 principal이 아니라 operator다(결정 6). 둘 다 1차에만 둔 공백임을 여기 적는다. 판정 근거는 셀 쪽 `verdicts.jsonl`과 스크립트 로그에 남는다.
5. **바꾸지 않는 것.** 다음은 그대로다.
   - Fleet admission·lease·stop latch·규칙집 law(FL-ESTOP·FL-HUMAN·FL-UNKNOWN 등)
   - CORE 안전 확인과 `/cmd_vel` 단독 발행(D-2)
   - 팔 단계(`two_person`) 자동 승인 범위(D-865 결정 5, D-938)
   - API Reference·`core_common.protocol` 스키마
6. **범위.** Pinky 한 대와 공급암 S(한 팔 OMX 셀, 기본 판정기 `container`)만 다룬다. 현장 사용은 관제 담당의 최종 승인과 현장 시험 기록이 있어야 연다. 승인되지 않으면 출발 스크립트의 `--confirm`(사람 확인 흐름)을 쓴다.

### Consequences

- 승인되면 관제 담당이 상세설계의 출발 조건 문구를 이 ADR로 고친다.
- 출발 스크립트는 기본이 자동 출발이고 `--confirm`이면 지금의 사람 확인 흐름이다(`omx-imitation-learning` 브랜치 `feat/kan-61-fleet-go-auto`).
- 남는 위험: 판정기가 잘못 성공을 내면 팔이 비켜나지 않았는데 Pinky가 떠날 수 있다. 줄이는 방법은 세 가지다: 판정 전 안전 계층의 접기, 출발 경고, 비상정지. 판정기의 실물 정확도는 아직 기록이 없다.
- 2차(별도 ADR): 판정 근거를 Fleet이 받는 계약을 만든다(D-797 §5 카메라 증거 또는 새 관측 producer). 그다음 출발을 D-865 정책 승인으로 옮겨 정책 principal로 기록한다.

### Validation

- 문서: `python tools/harness/rosy_harness.py lint`.
- 셀 쪽 스크립트: `omx-imitation-learning`의 단위 시험(가짜 Fleet 서버)만 했다. 실물 Fleet은 아직 시험하지 못했다(현장 Fleet 새 PC 주소 미확인). Pinky와 공급암으로도 시험하지 못했다.
- 현장 수용: 장원종 승인 뒤 한 대, 저속, 운영자 입회로 한다. 판정 성공 → 자동 출발 → 도착과 Ctrl+C 취소를 한 번씩 기록한다.
