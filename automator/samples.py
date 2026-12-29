from .db import encode, now

SAMPLES = {
    "social": dict(
        title="비교 우위는 어떻게 판단할까?",
        unit="시장경제와 지속가능발전",
        objective="기회비용을 비교해 비교 우위를 판단한다.",
        misconception="절대 우위가 비교 우위를 결정한다.",
        question="두 나라가 같은 시간 동안 생산할 수 있는 양이 다르다. 두 재화 모두 더 많이 생산하는 나라는 두 재화 모두에 비교 우위가 있다.",
        answer="X",
        reason="비교 우위는 포기해야 하는 다른 재화의 양, 즉 기회비용으로 판단한다. A국은 쌀 1단위당 옷 ½단위, B국은 옷 1단위를 포기하므로 쌀의 비교 우위는 A국에 있다.",
        conditions="같은 시간에 A국은 쌀 8 또는 옷 4, B국은 쌀 3 또는 옷 3을 생산한다. 기회비용은 일정하다.",
        exception="옷의 기회비용은 A국이 쌀 2단위, B국이 쌀 1단위이므로 옷은 B국에 비교 우위가 있다.",
        calculation="4 / 8 = 0.5",
        chart="A국 쌀=8,A국 옷=4,B국 쌀=3,B국 옷=3",
    ),
    "science": dict(
        title="닫힌 용기에서 질량은 변할까?",
        unit="변화와 다양성",
        objective="계의 경계를 정해 반응 전후의 질량을 비교한다.",
        misconception="기체가 생기면 전체 질량이 줄어든다.",
        question="밀폐한 용기 안에서 반응으로 CO₂가 생기면 용기와 내용물을 합한 전체 질량은 줄어든다.",
        answer="X",
        reason="기체도 질량을 가진다. 생성된 CO₂가 용기 안에 남아 있고 물질이 드나들지 않으므로 보통의 화학 반응에서는 반응 전후 전체 질량이 같다.",
        conditions="밀폐한 용기와 그 안의 모든 물질을 함께 비교한다. 일반적인 학교 실험의 측정 정밀도를 가정한다.",
        exception="열린 용기에서는 기체가 밖으로 빠져나가 저울에 올린 부분의 질량이 줄 수 있다.",
        calculation="",
        chart="반응 전=100,반응 후=100",
    ),
}


def seed(db):
    for channel, body in SAMPLES.items():
        if db.execute(
            "SELECT 1 FROM questions WHERE channel=? AND demo=1", (channel,)
        ).fetchone():
            continue
        qid = db.execute(
            """INSERT INTO questions(channel,current,state,demo,created)
                            VALUES(?,1,'draft',1,?)""",
            (channel, now()),
        ).lastrowid
        db.execute(
            "INSERT INTO revisions VALUES(?,1,?,NULL,?)",
            (
                qid,
                encode(
                    dict(
                        body,
                        kind="ox",
                        independent="",
                        review="",
                        change="초기 디자인 검토용 예시",
                    )
                ),
                now(),
            ),
        )
