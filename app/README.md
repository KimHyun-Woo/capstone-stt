# Closed-loop Self-Adaptation 기반 개인화 STT

현재 Desktop MVP는 **파일 선택 → 가져오기 → 전사 실행 → 원본/보정 비교
→ JSON 저장·복원 → TXT 저장**을 지원한다.
PCM WAV 파일은 실제로 관리 폴더에 복사하지만 **STT·교정·병합은 Mock**이다.
선택한 음성 내용과 관계없이 Desktop Mock JSON의 36개 구간을 표시한다.

- 36개 구간의 시간·STT 점수 표시, 11개 검토 구간 강조
- `패팻 → FeFET`, `레이그 → RAG` Mock 교정
- 원본과 후보 분리, 후보 적용·원본 유지 확정, 검토 확정/미확정 표시
- 전사 목록·병합 결과의 독립 스크롤바, 휠·스크롤바 드래그 이동
- 원본·교정 텍스트 검색, 검토 필요 구간 필터, 표시/전체 구간 수
- 단계 진행, 취소, 중복 실행 차단, 다시 처리
- 교정 실패 시 원본 유지
- PCM WAV 파일 선택·drag & drop, 관리 복사, 길이·크기·SHA-256 표시
- 앱 시작 시 최근 JSON 결과 복원, 중간 결과 보존
- 병합 결과 UTF-8 TXT 내보내기

B/C 단일 JSON subprocess Adapter를 구현하고 실제 JVM fixture 프로세스로 검증했다.
실제 B/C 모델 연결과 STT, Room은 후속 단계다. 앱의 기본 처리 경로는 Mock을 유지한다.
Android 전용 기능, Cloud STT, 적응 루프는 아직 구현하지 않았다.
[수정된 아키텍처와 통신 계약](docs/architecture.md)을 참고한다.
[B/C subprocess v1 초안과 연동 방법](docs/subprocess-protocol.md)에 요청·응답과 오류 규칙을 정리했다.
[B/C 전달용 요청사항과 JSON 예시](docs/team-integration-handoff.md)에 담당별 제출물과 합의 항목을 정리했다.
사용자 수정 전달 계약은 C targets/인접 Segment 문맥/terms와 오류 retryable을 포함하며,
모든 operation의 버전은 1.0이다. 앱의 C 요청은 targets/앞뒤 원본 Segment 1개씩/terms로 구현됐다.
문맥이 없으면 빈 배열이며, 용어는 ProcessAudioUseCase 호출의 terms 인자로 전달하고 기본값은 []이다.
현재 Desktop UI는 용어 입력을 제공하지 않아 기본 실행은 빈 용어 목록을 사용한다.
전체·구간 오류의 code/message/retryable을 저장·복원하며 자동 재시도는 하지 않는다. 저장소의 correction/main.py는 아직 payload.segments 계약이므로,
실제 연결 전에 C 실행체도 새 요청 형식에 맞춰야 한다.

기본 저장 위치는 `%LOCALAPPDATA%\Capstone`이다. `audio` 폴더에 가져온 음성,
`transcripts` 폴더에 버전이 있는 JSON 결과를 보관한다. '최근 결과'는 가장 최근
저장 결과 하나를 복원한다. 작업을 자동 재개하지 않으며 '다시 실행'은 새 전사를 생성한다.
파일 가져오기·복원·내보내기에 실패해도 현재 비교 결과는 유지된다.

## 사용 순서

1. **파일 선택** 또는 탐색기에서 앱 화면으로 **WAV 파일 1개를 끌어놓아** 가져온다.
   파일 선택과 TXT 저장은 Windows Common Item Dialog를 사용한다. 탐색기 주소 표시줄·검색·왼쪽 탐색 영역을 제공하며 WAV/TXT 필터와 저장 시 덮어쓰기 확인을 지원한다.
   원본은 유지하고 관리 폴더에 복사한다. MP3와 압축 WAV는 아직 지원하지 않는다.
2. **전사 실행**으로 Mock 파이프라인을 실행한다. 자동 교정은 미확정 후보다.
   검토 구간의 **후보 적용** 또는 **원본 유지**를 누르면 사용자 선택으로 확정하고 전체 결과를 다시 병합·저장한다.
   후보가 여러 개면 **후보 선택**으로 비교할 후보를 고른 뒤 적용한다. 원본 유지 후에도 후보를 다시 적용할 수 있다.
3. **TXT 저장**으로 병합 텍스트를 내보낸다.
4. 재시작하면 최근 결과가 자동 복원된다. **최근 결과** 버튼으로 다시 읽을 수 있다.

처리 중이거나 파일 선택창이 열려 있으면 드롭 가져오기를 차단한다.
여러 파일·잘못된 형식·손상 WAV는 오류 메시지를 표시하며 기존 결과를 유지한다.
검색은 영문 대소문자를 구분하지 않으며 앞뒤 공백은 무시한다. **검토 필요만**과 검색은 함께 적용된다.
**Ctrl+F**로 검색창에 이동하고, 검색창에서 **Esc**로 검색어를 지운다. **초기화**는 검색과 검토 필터를 모두 해제한다.
필터는 목록 표시만 변경한다. 병합 결과와 TXT 저장은 전체 전사 결과를 사용한다.
검토 필터는 B가 표시한 모든 검토 대상 구간을 포함하므로 확정한 구간도 표시한다.
확정 수와 미확정 수는 전체 결과 기준이다. 재병합·저장 중에는 다른 검토·전사·파일 작업을 차단한다.
병합이나 저장에 실패하면 이전 선택과 결과를 유지한다. **다시 실행**은 새 전사이며 이전 확정 선택을 복사하지 않는다.
사용자 선택은 JSON에 저장되어 재시작·최근 결과 복원과 TXT 내보내기에 반영된다.

## 스크롤 검증용 Mock JSON

Desktop의 기본 전사 데이터는 [scroll-transcript.json](app/shared/src/jvmMain/resources/mock/scroll-transcript.json)에서 읽는다.
36개 구간에 짧은 문장과 긴 문장, 11개 검토 구간, 10개 교정 구간, 교정 없이 원본을 유지하는 검토 구간,
STT 점수가 없는 구간을 포함한다. 약 2,900자의 병합 결과로 목록과 하단 영역의 스크롤을 확인할 수 있다.

JSON의 `original_text`, `confidence`, `review` 또는 구간 목록을 수정한 뒤 앱을 다시 실행한다.
WAV 파일을 가져와 **전사 실행**을 누르거나, 기존 결과가 복원된 상태라면 **다시 실행**을 누른다.
구간 ID는 중복 없이 유지하고 시간은 ms 단위로 시작 순서에 맞춘다. 실제 입력 음성과 샘플 시간은 무관하다.
JSON은 앱 리소스로 패키징되며, 공통 단위 테스트용 4구간 Mock은 별도로 유지한다.

## Desktop 실행과 검증

프로젝트 루트의 PowerShell에서 실행한다. Java와 Gradle이 요구하는 기존 SDK 환경이 필요하다.

```powershell
# Desktop 앱 실행
.\scripts\desktop.ps1

# Desktop 컴파일 및 공유 JVM 테스트
.\scripts\desktop.ps1 -Verify
```

스크립트는 Windows JDK의 `Unable to establish loopback connection` 문제를 피하도록
JVM 소켓 임시 경로를 프로젝트 `.gradle`로 지정한다. 호출 종료 시 환경 변수를 복원한다.

일반 Gradle 명령도 사용할 수 있다:

```powershell
.\gradlew.bat :app:desktopApp:run
.\gradlew.bat :app:desktopApp:compileKotlin :app:shared:jvmTest
```

## 코드 위치

- `core/src/commonMain`: 불변 Domain, 서비스/저장소 계약, 처리·가져오기·복원·내보내기 UseCase
- `app/shared/src/commonMain`: ViewModel·UI, Mock 서비스, InMemory 저장소
- `app/shared/src/jvmMain`: Desktop 파일 선택·입출력, Snapshot JSON 저장소, subprocess 실행·서비스 Adapter, Desktop 조립
- `app/desktopApp/src/main`: Desktop 진입점과 의존성 조립
- `app/shared/src/commonTest`, `jvmTest`: 파이프라인·파일·저장·ViewModel·실제 자식 프로세스 통합 테스트

아래는 유지 중인 기존 KMP 템플릿 구성이다. 현재 개발·검증 대상은 Desktop JVM이다.

---

This is a Kotlin Multiplatform project targeting Android, iOS, Web, Desktop (JVM), Server.

* [/app/iosApp](./app/iosApp/iosApp) contains an iOS application. Even if you’re sharing your UI with Compose Multiplatform,
  you need this entry point for your iOS app. This is also where you should add SwiftUI code for your project.

* [/app/shared](./app/shared/src) is for code that will be shared across your Compose Multiplatform applications.
  It contains several subfolders:
  - [commonMain](./app/shared/src/commonMain/kotlin) is for code that’s common for all targets.
  - Other folders are for Kotlin code that will be compiled for only the platform indicated in the folder name.
    For example, if you want to use Apple’s CoreCrypto for the iOS part of your Kotlin app,
    the [iosMain](./app/shared/src/iosMain/kotlin) folder would be the right place for such calls.
    Similarly, if you want to edit the Desktop (JVM) specific part, the [jvmMain](./app/shared/src/jvmMain/kotlin)
    folder is the appropriate location.

* [/core](./core/src) is for the code that will be shared between all targets in the project.
  The most important subfolder is [commonMain](./core/src/commonMain/kotlin). If preferred, you
  can add code to the platform-specific folders here too.

* [/server](./server/src/main/kotlin) is for the Ktor server application.

### Running the apps

Use the run configurations provided by the run widget in your IDE's toolbar. You can also use these commands and options:

- Android app: `./gradlew :app:androidApp:assembleDebug`
- Desktop app:
  - Hot reload: `./gradlew :app:desktopApp:hotRun --auto`
  - Standard run: `./gradlew :app:desktopApp:run`
- Server: `./gradlew :server:run`
- Web app:
  - Wasm target (faster, modern browsers): `./gradlew :app:webApp:wasmJsBrowserDevelopmentRun`
  - JS target (slower, supports older browsers): `./gradlew :app:webApp:jsBrowserDevelopmentRun`
- iOS app: open the [/app/iosApp](./app/iosApp) directory in Xcode and run it from there.

### Running tests

Use the run button in your IDE's editor gutter, or run tests using Gradle tasks:

- Android tests: `./gradlew :app:shared:testAndroidHostTest`
- Desktop tests: `./gradlew :app:shared:jvmTest`
- Server tests: `./gradlew :server:test`
- Web tests:
  - Wasm target: `./gradlew :app:shared:wasmJsTest`
  - JS target: `./gradlew :app:shared:jsTest`
- iOS tests: `./gradlew :app:shared:iosSimulatorArm64Test`

---

Learn more about [Kotlin Multiplatform](https://www.jetbrains.com/help/kotlin-multiplatform-dev/get-started.html),
[Compose Multiplatform](https://kotlinlang.org/compose-multiplatform/),
[Kotlin/Wasm](https://kotl.in/wasm/)…

We would appreciate your feedback on Compose/Web and Kotlin/Wasm in the public Slack channel [#compose-web](https://slack-chats.kotlinlang.org/c/compose-web).
If you face any issues, please report them on [YouTrack](https://youtrack.jetbrains.com/newIssue?project=CMP).

## 오류 정보 저장·복원

구간 오류는 Snapshot의 failures에 segmentId, code, 원문 message, retryable을 저장한다.
전체 호출 오류는 전사 전 실패도 표현할 수 있도록 별도 PipelineFailureRepository를 사용한다.
Desktop은 %LOCALAPPDATA%/Capstone/errors/latest.json에 최근 전체 호출 오류 하나를 원자적으로 저장한다.
transcriptId, 입력 AudioAsset, operation, code/message/retryable과 수신 가능한 requestId를 보존한다.
이는 오류 진단 데이터이며 PipelineJob 영속 시스템이나 자동 작업 재개가 아니다.

최근 결과 복원 시 오류와 Snapshot의 transcriptId가 같은 경우에만 함께 표시한다.
전사 자체가 실패하면 오래된 성공 결과를 해당 실패의 결과로 표시하지 않고 오류와 입력 음성만 복원한다.
C 전체 실패는 각 검토 구간에도 같은 오류 정보를 남기고 원본으로 병합을 계속한다.
B 전사·병합 실패는 중단하며 이미 저장한 원본·후보·이전 검토 선택을 유지한다.
취소는 실패로 기록하지 않는다. 오류 파일은 다음 처리/실제 재검토 시 초기화하고 최근 전체 오류 하나만 보관한다.
기존 Transcript Snapshot의 구간 오류는 해당 결과에 남는다.
재검토 성공 후에는 이전 전체 병합 오류를 더 이상 표시하지 않는다.

모듈이 반환한 retryable true/false는 그대로 보존한다. 로컬 프로세스/프로토콜 오류와 과거 저장 결과처럼
근거가 없는 경우 null로 둔다. Boolean 값만으로 자동 재시도하거나 검토 구간만 재처리하지 않는다.
다시 실행은 기존과 같이 새로운 전체 전사를 만든다.
오류 저장 자체가 실패하면 원래 예외를 유지하고 저장 오류를 suppressed 진단으로 연결한다.
오류 데이터 저장이 디스크 장애까지 극복한다고 보장하지 않는다.
