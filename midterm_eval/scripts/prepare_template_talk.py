"""Prepare a ten-minute talk in the original nine-slide template order."""
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / 'results/runs/template_revision'
WORK.mkdir(parents=True, exist_ok=True)
N = json.loads((ROOT / 'results/deck_numbers.json').read_text(encoding='utf-8'))
N.update(json.loads((ROOT/'deliverables/cer_statistics.json').read_text(encoding='utf-8')))
d = lambda key: N[key]['display']
notes = ROOT / 'deliverables/speaker_notes.md'
if notes.exists() and not (WORK / 'speaker_notes_previous.md').exists():
    shutil.copyfile(notes, WORK / 'speaker_notes_previous.md')

slides = []
def add(title, seconds, script, cue, qa, refs):
    slides.append(dict(slide=len(slides)+1, title=title, seconds=seconds,
                       script=script.strip(), cue=cue, qa=qa, refs=refs))

add('주제 리마인드',45,"""
안녕하세요. 캡스톤 5조의 저비용 로컬 기반 개인화 음성인식 서비스를 소개하겠습니다. 저희가 만들고 있는 것은 녹음 파일을 내 컴퓨터에서 받아쓰고, 인식이 불확실한 부분만 인공지능으로 교정하는 데스크톱 프로그램입니다.

화면의 흐름을 보시면, 사용자가 WAV 파일을 선택하면 위스퍼가 먼저 음성을 글자로 바꿉니다. 그다음 인식 점수가 불확실한 구간을 골라 젬마에 보내고, 사용자가 원본과 교정 후보를 비교해 최종 결과를 저장합니다. 모든 과정을 로컬에서 처리하므로 녹음 내용을 외부 서버로 전송하지 않습니다.

강의나 회의에서 반복되는 전문용어를 교정에 반영하는 것이 개인화의 방향입니다. 오늘은 처음 계획한 기능을 어디까지 구현했는지, 실제 평가에서 정확도와 처리 속도가 어땠는지, 그리고 비용을 어떻게 추정했는지 순서대로 말씀드리겠습니다.
""",'구조도의 파일 선택, STT, 저신뢰 구간, 교정 순서로 가리킨다.',
'Q. 개인화 학습을 완료했나요?\nA. 현재는 사용자 용어를 교정 지시문에 반영하는 수준입니다. 사용자 데이터로 모델을 재학습하는 기능은 구현하지 않았습니다.',[])

add('프로포절 계획 대비 진행 수준',75,"""
먼저 프로포절에서 약속한 내용과 현재 진행 수준입니다. 템플릿의 표처럼 앱, 음성인식, 교정, 통합을 나눠서 정리했습니다.

앱은 파일 선택부터 전사, 원본과 후보의 비교, 사용자 검토, JSON 저장과 TXT 내보내기까지 구현했습니다. 실제 위스퍼와 젬마를 호출하고 교정 지시문도 앱에서 수정할 수 있습니다. DB 기반 저장과 클라우드 모드는 아직 구현하지 않았습니다.

음성인식 파트는 위스퍼 전사, 구간별 NLL 점수, 저신뢰 구간 표시와 병합이 앱에 연결됐습니다. 교정 파트는 젬마 호출과 용어 지원을 구현했고, 이번에는 GPU에서 전체 평가를 진행했습니다. 현재 검토하는 과제는 교정 대상을 고르는 기준과 과교정의 원인입니다.

오른쪽은 직접 녹음한 파일로 확인한 실제 앱 화면입니다. 젠마라는 인식 결과는 젬마로, 전문 영어는 전문용어로 교정됐습니다. 사용자가 후보를 적용하거나 원본을 유지한 뒤 결과를 저장하는 흐름도 확인했습니다. 다만 실시간 계수라고 말한 부분이 실시간 개수로 남았습니다. 따라서 실제 연결과 기본 흐름은 완성했지만, 교정이 모든 오류를 해결하는 수준은 아닙니다. 다음 결과에서는 이 한계를 숨기지 않고 설명하겠습니다.
""",'왼쪽 표의 완료 열을 먼저 설명한 뒤 오른쪽 시연 화면을 가리킨다. 재실행 대기 대신 저장된 화면으로 설명한다.',
'Q. 시연에 AI Hub 음성을 썼나요?\nA. 시연은 직접 녹음한 프로젝트 소개 파일입니다. AI Hub 평가 음성과 원문은 발표 화면에 넣지 않았습니다.',[])

add('테스트 설계와 이유',80,f"""
다음은 테스트 설계입니다. 실제 타깃은 강의와 회의지만, 정확도를 계산하려면 사람이 작성한 정답 전사가 필요합니다. 그래서 이번 중간평가에서는 AI Hub의 방송콘텐츠 대화체 음성인식 데이터 중 지식교육과 시사 분야를 사용했습니다. 전문용어의 위치도 표시돼 있어 일반적인 글자 오류와 용어 인식을 나눠 볼 수 있습니다.

같은 방송 구간을 배경음까지 포함한 넓게 조건과 발화만 모은 조건으로 만들었습니다. 조건마다 {d('n_samples')}개를 평가했고, 분량은 각각 {d('audio_min')}와 {d('audio_min_utt')}입니다. 같은 구간을 사용해 자르는 방식에 따른 차이를 비교했습니다. 다만 방송 데이터가 실제 강의나 회의와 완전히 같지는 않기 때문에, 결과를 모든 녹음에 일반화할 수는 없습니다.

주 지표는 CER, 즉 정답 글자에 비해 틀리거나 빠지거나 추가된 글자가 얼마나 있는지 나타내는 글자 오류율입니다. 조사와 어미, 공백의 변화도 오류에 포함합니다. 같은 정규화 규칙에서 어와 음 같은 일부 간투어는 제거하지만, 그와 이제, 네는 일반 단어로도 쓰이므로 유지합니다. 전문용어 적중률과 샘플별 변화, 처리시간과 메모리도 함께 확인했습니다.

평가에서는 기본 교정 지시문을 사용했고, 정답 용어를 교정 입력으로 주지 않았습니다. 정답 용어는 채점에만 사용했습니다. 따라서 뒤에서 보여 드리는 용어 정확도 변화는 기본 교정의 관찰 결과이며, 개인화 효과를 검증한 결과는 아닙니다. 비용은 오디오 한 시간이라는 동일한 기준으로 환산했습니다.
""",'데이터, 지표, 비용 기준의 세 영역을 순서대로 설명한다.',
'Q. 왜 자체 녹음만으로 평가하지 않았나요?\nA. 자체 녹음은 앱의 동작 확인에 사용했습니다. 정확도 평가는 정답 전사와 용어 표시가 있는 자료를 사용했고, 실제 사용 환경과의 차이는 한계로 기록했습니다.',
['n_samples','audio_min','audio_min_utt'])

add('정확도와 교정 효과',100,f"""
정확도 결과입니다. CER은 정답과 출력 사이의 대체, 삭제, 삽입 오류 수를 정답 글자 수로 나눈 값이며 낮을수록 좋습니다. 이번 주 지표에는 공백도 글자로 포함합니다. 문장부호와 숫자 표기는 같은 규칙으로 정규화한 뒤 비교했습니다.

오른쪽 아래 계산을 보시면, 넓게 조건의 전체 정답은 {d('cer_ref_chars')}글자입니다. 교정 전 오류 {d('cer_errors_before')}개를 이 글자 수로 나누고 백을 곱하면 {d('cer_before')}가 나옵니다. 교정 후에는 오류가 {d('cer_errors_after')}개가 되어 {d('cer_after')}입니다. 파일별 CER을 단순 평균한 값이 아니라 전체 오류와 정답 글자 수를 합산한 결과입니다.

따라서 넓게 조건은 {d('cer_delta')}만큼 악화했습니다. 발화만 조건은 {d('cer_before_utt')}에서 {d('cer_after_utt')}로 소폭 개선됐습니다. 두 조건에서 일관된 전체 정확도 개선은 확인하지 못했습니다.

전문용어 적중률은 별도 지표입니다. 표시된 용어 {d('cer_term_total')}개 중 교정 전 {d('cer_term_hits_before')}개, 교정 후 {d('cer_term_hits_after')}개가 적중해 {d('term_before')}에서 {d('term_after')}로 올랐습니다. 용어를 더 맞혀도 다른 글자를 빠뜨리면 전체 CER은 나빠질 수 있습니다. CER은 글자 일치를 측정하므로 가독성이나 의미 보존을 직접 평가한 결과로 해석하지 않습니다.

아래의 샘플 비율은 평가 파일 {d('cer_samples')}개 중 개선 {d('cer_improved_count')}개, 동일 {d('cer_same_count')}개, 악화 {d('cer_worse_count')}개를 퍼센트로 바꾼 것입니다. 이 비율은 샘플 개수이고 CER은 글자 오류 수라 서로 다릅니다. 다음 분석에서는 각 샘플에서 오류가 얼마나 줄거나 늘었는지 보겠습니다. 작은 평가 집합의 단일 실행이므로 일반적인 성능 우위를 주장하지는 않습니다.
""",'오른쪽 아래 CER 계산식, 왼쪽 막대, 용어 적중 분모, 샘플 비율의 분모를 차례대로 설명한다.',
'Q. 왜 용어 적중률과 CER의 방향이 다른가요?\nA. 용어는 해당 용어가 들어 있는지만 보고 CER은 전체 글자의 대체·삭제·삽입을 계산하기 때문입니다.\nQ. 데이터셋 공식 CER과 비교할 수 있나요?\nA. 공식 CER은 학습된 모델의 별도 평가 결과이며 같은 조건의 직접 비교는 아닙니다.',
['cer_before','cer_after','cer_delta','cer_before_utt','cer_after_utt','term_before','term_after','cer_ref_chars','cer_errors_before','cer_errors_after','cer_term_total','cer_term_hits_before','cer_term_hits_after','cer_samples','cer_improved_count','cer_same_count','cer_worse_count'])

add('속도와 리소스',70,f"""
다음은 처리 속도와 메모리입니다. 이번 PC는 RTX 4060 Ti와 8GB GPU 메모리를 사용했습니다. 왼쪽의 RTF는 처리시간을 오디오 길이로 나눈 값이며, 작을수록 빠릅니다. 넓게 조건에서는 음성인식이 약 {d('rtf_stt')}, 교정이 약 {d('rtf_llm')}, 전체가 약 {d('rtf_total')}였습니다.

즉, 약 사십 분의 오디오를 순수 처리시간 기준 {d('processing')}에 처리했습니다. 발화만 조건은 {d('processing_utt')}였습니다. 오른쪽 분포에서는 샘플별 전체 RTF가 실시간 기준선보다 낮은 것을 볼 수 있습니다. 다만 이는 한 PC에서 측정한 결과이므로 GPU가 없는 노트북에서도 같은 속도가 나온다는 뜻은 아닙니다.

피크 RAM은 측정한 STT 프로세스에서 {d('ram_stt')}, Ollama 쪽에서 {d('ram_llm')}였고, STT 피크 VRAM은 {d('vram_stt')}였습니다. 이 값들을 더해 PC 전체 메모리 사용량이라고 해석하지는 않습니다. 교정 중 장치 전체 GPU 메모리 사용량은 결과 시트에 별도로 기록했습니다.

STT 모델 로딩 {d('stt_load')}와 LLM 워밍업 {d('llm_load')}는 처리시간에서 분리했습니다. 앱을 처음 켜고 기다리는 전체 시간과 평가 스크립트의 순수 처리시간은 기준이 다릅니다. 따라서 실제 사용성은 앱 실행 흐름과 함께 확인해야 합니다.
""",'RTF 두 칸과 메모리 네 칸을 짚은 뒤 분포의 실시간 기준선을 설명한다.',
'Q. RTF는 앱에서 기다리는 전체 시간인가요?\nA. 평가 스크립트의 순수 처리시간입니다. 모델 로딩·워밍업·UI 준비시간은 별도로 봐야 합니다.',
['rtf_stt','rtf_llm','rtf_total','processing','processing_utt','ram_stt','ram_llm','vram_stt','stt_load','llm_load'])

add('비용과 시장성',85,f"""
이번 평가에서 중요하게 본 요소는 비용입니다. 왼쪽은 오디오 한 시간 처리 비용을 비교한 그래프입니다. 클라우드는 조사한 공식 공개 단가로 계산했고, 실제 API를 호출해 청구서를 받은 결과는 아닙니다. 환율도 {d('fx')}원이라는 시나리오 값입니다. 공식 페이지에서 확인한 서비스만 그래프에 표시했습니다.

로컬은 측정한 처리시간에 소비전력과 전기요금을 곱해 계산했습니다. PC 전체 소비전력을 {d('watt')}와트로 가정했을 때 전기요금은 오디오 한 시간당 약 {d('cost_local')}였습니다. 전력계로 측정한 값은 아니므로 추정치입니다. 파워서플라이에 적힌 정격 용량을 실제 소비전력으로 사용하지 않았습니다.

오른쪽 위의 손익분기 RTF는 {d('breakeven_min')}입니다. 현재 전력과 요금 가정에서는 처리시간이 오디오 길이의 이 값보다 짧으면, 로컬 전기요금이 조사한 클라우드 최저가보다 낮다는 의미입니다. 하지만 이것은 전기요금만 비교한 계산이고 PC 구매비나 감가상각, 유지보수와 인건비를 포함한 총운영비는 아닙니다.

오른쪽 아래는 월 {d('hours_month')}시간을 사용하는 시나리오입니다. Google은 {d('cloud_month')}, 조사한 최저가 클라우드는 {d('cloud_min_month')}, 로컬 전기요금은 약 {d('local_month')}로 계산됐습니다. 하이브리드는 로컬에서 먼저 전사하고 저신뢰 구간만 클라우드로 보내는 비용 시나리오이며, 약 {d('hybrid_month')}입니다. 이 방식의 정확도와 속도는 아직 직접 측정하지 않았습니다.

기존 PC에서 외부 전송 없이 처리하고 전기요금을 낮출 가능성을 확인했습니다. 무료 서비스보다 항상 유리하다거나 서로 다른 서비스가 같은 품질이라는 뜻은 아닙니다. 실제 품질과 비용을 함께 비교해야 합니다.
""",'왼쪽 비용 막대, 오른쪽 손익분기, 월 사용량 순서로 설명한다. 추정치·전력 가정·하드웨어 구매비 제외를 반드시 말한다.',
'Q. 무료 서비스와 비교하면 어떤가요?\nA. 무료 범위 안에서는 유료 API 비용 비교가 그대로 적용되지 않습니다. 로컬 처리와 용어 지원의 가치, 실제 사용량과 품질을 함께 비교해야 합니다.\nQ. API 속도도 측정했나요?\nA. 아닙니다. 현재 클라우드 비용은 공개 단가에 따른 시나리오입니다.',
['fx','watt','cost_local','breakeven_min','hours_month','cloud_month','cloud_min_month','local_month','hybrid_month'])

add('교정 오류와 CER 해석',95,f"""
왜 CER이 높아졌는지 오류 수를 다시 집계했습니다. 넓게 조건에서 개선 샘플들이 줄인 오류는 {d('cer_removed')}개지만, 악화 샘플들이 늘린 오류는 {d('cer_added')}개였습니다. 그 차이인 {d('cer_net_errors')}개가 전체 오류 증가입니다. 개선과 악화의 파일 수가 비슷해도 한 파일에서 많이 악화되면 전체 결과가 나빠질 수 있습니다.

왼쪽 표에서 대체 오류는 {d('cer_sub_before')}개에서 {d('cer_sub_after')}개로, 삽입 오류는 {d('cer_insert_before')}개에서 {d('cer_insert_after')}개로 줄었습니다. 하지만 삭제 오류는 {d('cer_delete_before')}개에서 {d('cer_delete_after')}개로 {d('cer_delete_delta')}개 늘었습니다. 삭제는 정답과의 글자 비교에서 빠졌다는 뜻이며, 모두 중요한 내용이 사라졌다는 뜻으로 해석하지는 않습니다.

오른쪽을 보시면 공백 관련 편집은 {d('cer_space_errors_before')}개에서 {d('cer_space_errors_after')}개로, 전체 오류의 {d('cer_space_share_before')}와 {d('cer_space_share_after')}를 차지합니다. 조사와 어미, 유지된 추임새도 CER에 포함합니다. 다만 조사와 추임새까지 합친 비중은 아직 확인하지 않았으므로 대부분이라고 단정하지 않습니다.

공백을 제외한 CER도 {d('cer_ns_before_precise')}에서 {d('cer_ns_after_precise')}로 악화됐습니다. c0001의 누락도 {d('cer_case_delete_before')}개에서 {d('cer_case_delete_after')}개로 늘었습니다. 이 현상은 확인했지만, 의미 손실이 얼마나 컸는지는 별도 검토가 필요합니다.

군말이나 반복을 정리하면 읽기에는 편해져도 실제 발화와의 글자 일치는 나빠질 수 있습니다. 따라서 충실한 받아쓰기와 문장 정리의 목적을 구분하고, 큰 삭제를 검토하면서 의미 보존과 가독성을 추가로 평가하겠습니다. 조사 변경은 의미를 바꿀 수도 있으므로 모두 무해하다고 보지는 않습니다.
""",'왼쪽 오류 합계와 삭제 행, 오른쪽 공백 비중을 설명한다. CER 변화와 의미 손실을 구분하고 조사·추임새 비중은 미확정이라고 말한다.',
f"Q. 조사나 추임새를 지운 것이 대부분 아닌가요?\nA. 공백 관련 비중은 {d('cer_space_share_before')}와 {d('cer_space_share_after')}로 확인했습니다. 조사·추임새까지 합친 비중은 미확정이며, 의미 보존은 별도 평가가 필요합니다.\nQ. c0001에서는 무엇을 확인했나요?\nA. 오류 {d('cer_case_errors_before')}→{d('cer_case_errors_after')}개, 출력 {d('cer_case_output_before')}→{d('cer_case_output_after')}글자, 누락 {d('cer_case_delete_before')}→{d('cer_case_delete_after')}개입니다. 이 수치만으로 중요한 내용 손실을 확정하지 않습니다.\nQ. 실패 구간 때문에 CER이 올라갔나요?\nA. 실패 {d('failed')}구간은 원문을 유지했습니다. 직접 증가한 오류는 적용된 교정 결과에서 생겼습니다.",
['cer_removed','cer_added','cer_net_errors','cer_sub_before','cer_sub_after','cer_insert_before','cer_insert_after','cer_delete_before','cer_delete_after','cer_delete_delta','cer_ns_before_precise','cer_ns_after_precise','cer_case_errors_before','cer_case_errors_after','cer_case_output_before','cer_case_output_after','cer_case_delete_before','cer_case_delete_after','failed','cer_space_errors_before','cer_space_errors_after','cer_space_share_before','cer_space_share_after'])

add('향후 계획',45,"""
마지막으로 향후 계획입니다. 템플릿의 일정 흐름에서 중간발표 시점에는 실제 모델의 앱 연결, GPU 평가, 직접 녹음한 파일의 검토와 저장까지 완료했습니다. 현재는 발표 자료를 정리하고 실제 사용 흐름을 확인하는 단계입니다.

다음 단계에서는 교정 품질을 개선하겠습니다. 저신뢰 기준과 사용자 용어 목록의 효과를 비교하고, 큰 삭제를 검토하겠습니다. 충실한 받아쓰기와 문장 정리 목적을 구분해 의미 보존과 가독성도 평가할 계획입니다. 이후 강의 자료 PDF에서 전문용어와 고유명사를 추출해 교정에 연결하려고 합니다. 문서 용어 자동 추출은 아직 구현하지 않았습니다.

최종 발표에서는 허가된 직접 녹음 자료로 클라우드와 정확도, 속도, 비용을 실제로 비교하고 사용자가 결과를 검토하는 과정을 평가하겠습니다. 클라우드 모드 역시 현재 완료 기능이 아니라 이후 과제입니다.

로컬 전사와 교정 흐름을 완성했고 빠른 처리와 낮은 전기요금 가능성을 확인했습니다. 남은 목표는 과교정을 줄여 강의와 회의에서 믿고 검토할 수 있는 프로그램으로 만드는 것입니다.
""",'타임라인의 완료 시점과 다음 단계·문서 용어 추출·최종 비교를 구분한다.',
'Q. PDF 용어 추출이나 클라우드 모드는 현재 되나요?\nA. 아직입니다. 향후 구현과 비교 평가 과제로 구분했습니다.',[])

add('질의응답',5,'이상으로 캡스톤 5조의 중간발표를 마치겠습니다. 질문 받겠습니다.',
    '발표를 마치고 질문을 기다린다. 질의응답 시간은 본문 목표 시간에 포함하지 않는다.',
    '공유용 결과 시트와 측정 조건을 근거로 답한다. 성능을 일반화하거나 전력 가정을 실측이라고 말하지 않는다.',[])

assert sum(s['seconds'] for s in slides)==600
for s in slides:
    s['sources']=[dict(key=k, ref=N[k]['ref'], display=d(k)) for k in s['refs']]
plan={'target_seconds':600,'slide_count':9,'timing_basis':'planned allocation, not measured rehearsal',
      'reference':'templates/midterm_reference.pptx','slides':slides}
(ROOT/'deliverables/presentation_plan.json').write_text(json.dumps(plan,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
lines=['# 템플릿 순서에 맞춘 10분 발표 대본','',
       '- 본문 목표 10분. 아래 시간은 배분 계획이며 실제 낭독을 측정한 시간이 아니다.',
       '- 9장 구성. 앱 시연은 저장된 화면으로 설명하며 질의응답 시간은 별도.',
       '- 처음 연습은 타이머로 확인하고, 숫자를 읽은 뒤 의미를 설명하는 속도로 조절한다.','',
       '| 슬라이드 | 내용 | 구간 | 배분 |','|---|---|---|---|']
t=0
for s in slides:
    end=t+s['seconds'];lines.append(f"| {s['slide']} | {s['title']} | {t//60}:{t%60:02d}–{end//60}:{end%60:02d} | {s['seconds']}초 |");t=end
for s in slides:
    lines += ['',f"## {s['slide']}. {s['title']}",'',f"발표 시간: {s['seconds']}초",'',s['script'],'',
              f"진행 메모: {s['cue']}",'',s['qa'],'','<details><summary>숫자와 자료 출처</summary>','']
    lines += [f"- {x['key']}: `{x['ref']}` = {x['display']}" for x in s['sources']]
    if s['slide'] in (2,7):lines+=['- 직접 녹음 시연: `demo/DEMO.md`, `../screenshots/app_demo_reviewed.png`']
    if s['slide']==6:lines+=['- 공개 단가의 조사 시점: 2026-10-10. 현재 시세·요금의 보장이 아닌 비용 시나리오.',
                             '- https://cloud.google.com/speech-to-text/pricing',
                             '- https://developers.openai.com/api/docs/pricing']
    lines+=['','</details>']
notes.write_text('\n'.join(lines)+'\n',encoding='utf-8')
print('Talk prepared: 9 slides, 600 seconds planned; spoken-script characters:',sum(len(s['script']) for s in slides))
