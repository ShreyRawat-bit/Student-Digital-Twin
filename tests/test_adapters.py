"""Adapter contract and OULAD structural behaviour."""

from __future__ import annotations

import pandas as pd
import pytest

from student_twin.adapters import REGISTRY, OULADAdapter, RawDataMissing, get_adapter
from student_twin.schema import CanonicalType


def test_registry_exposes_both_adapters():
    assert {"oulad", "synthetic"} <= set(REGISTRY)


def test_synthetic_is_deterministic():
    a = get_adapter("synthetic", n_students=20, n_weeks=8, seed=3).load()
    b = get_adapter("synthetic", n_students=20, n_weeks=8, seed=3).load()
    assert len(a.events) == len(b.events)
    assert a.outcomes.base_rate == b.outcomes.base_rate


def test_synthetic_declares_lifestyle_unavailable():
    """The proposal wants lifestyle and self-report channels; no adapter has them."""
    cov = get_adapter("synthetic").coverage()
    assert CanonicalType.ACTIVITY_LOG.value in cov.unavailable
    assert CanonicalType.PERCEIVED_LOAD.value in cov.unavailable


def test_oulad_declares_coverage_without_data_present():
    """Coverage must be answerable before paying the load cost."""
    cov = OULADAdapter(root="does/not/exist").coverage()
    assert CanonicalType.CONTENT_VIEW.value in cov.available
    assert CanonicalType.PERCEIVED_LOAD.value in cov.unavailable
    assert "granularity" in cov.notes


def test_oulad_refuses_to_invent_data():
    """Missing raw data must raise with placement instructions, never fall back."""
    ad = OULADAdapter(root="does/not/exist")
    assert ad.is_available() is False
    with pytest.raises(RawDataMissing) as exc:
        ad.load()
    msg = str(exc.value)
    assert "studentVle.csv" in msg
    assert "data/README.md" in msg


def test_oulad_discipline_map_matches_documentation():
    from student_twin.adapters.oulad import DISCIPLINE

    social = {m for m, d in DISCIPLINE.items() if d == "social_science"}
    stem = {m for m, d in DISCIPLINE.items() if d == "stem"}
    assert social == {"AAA", "BBB", "GGG"}
    assert stem == {"CCC", "DDD", "EEE", "FFF"}


def test_outcomes_carry_censoring(small_data):
    df = small_data.outcomes.df
    assert set(["event_week", "event_observed"]) <= set(df.columns)
    completers = df[~df["event_observed"]]
    assert completers["event_week"].isna().all(), "censored students must have no event week"


# -- OULAD defects, on a miniature fixture with the real column names --------
#
# Each row is here to exercise one known defect: '?' sentinels (imd_band,
# date_registration, assessment date, score), person 200 enrolled in two
# presentations, person 300 withdrawing before the module starts, person 500
# failing with an unregistration date (a contradictory record found in the
# real data), person 600 withdrawing after the module ended, and an
# `ouelluminate` site.

_OULAD_FIXTURE = {
    "courses.csv": """code_module,code_presentation,module_presentation_length
AAA,2013J,268
AAA,2014J,269
""",
    "assessments.csv": """code_module,code_presentation,id_assessment,assessment_type,date,weight
AAA,2013J,1752,TMA,19,10
AAA,2013J,1757,Exam,?,100
AAA,2014J,1758,TMA,19,10
""",
    "studentInfo.csv": """code_module,code_presentation,id_student,gender,region,highest_education,imd_band,age_band,num_of_prev_attempts,studied_credits,disability,final_result
AAA,2013J,100,M,East Anglian Region,HE Qualification,?,55<=,0,240,N,Pass
AAA,2013J,200,F,Scotland,A Level or Equivalent,20-30%,35-55,0,60,N,Fail
AAA,2014J,200,F,Scotland,A Level or Equivalent,20-30%,35-55,1,60,N,Pass
AAA,2013J,300,M,Wales,Lower Than A Level,10-20,0-35,0,60,N,Withdrawn
AAA,2013J,400,F,London Region,HE Qualification,50-60%,0-35,0,120,N,Withdrawn
AAA,2013J,500,M,Wales,HE Qualification,30-40%,35-55,0,60,N,Fail
AAA,2013J,600,F,Wales,HE Qualification,30-40%,35-55,0,60,N,Withdrawn
""",
    "studentRegistration.csv": """code_module,code_presentation,id_student,date_registration,date_unregistration
AAA,2013J,100,-50,
AAA,2013J,200,?,
AAA,2014J,200,-20,
AAA,2013J,300,-30,-10
AAA,2013J,400,-5,30
AAA,2013J,500,-9,0
AAA,2013J,600,-9,444
""",
    "studentAssessment.csv": """id_assessment,id_student,date_submitted,is_banked,score
1752,100,18,0,78
1752,200,20,0,?
1758,200,18,0,90
1752,400,19,0,50
""",
    "vle.csv": """id_site,code_module,code_presentation,activity_type,week_from,week_to
1,AAA,2013J,forumng,?,?
2,AAA,2013J,ouelluminate,?,?
3,AAA,2014J,oucontent,?,?
""",
    "studentVle.csv": """code_module,code_presentation,id_student,id_site,date,sum_click
AAA,2013J,100,1,3,5
AAA,2013J,100,2,10,2
AAA,2013J,200,1,3,4
AAA,2014J,200,3,3,7
AAA,2013J,300,1,-5,1
AAA,2013J,400,1,5,3
""",
}


@pytest.fixture
def oulad_root(tmp_path):
    for name, text in _OULAD_FIXTURE.items():
        (tmp_path / name).write_text(text, encoding="ascii")
    return tmp_path


def test_oulad_question_mark_is_missing_not_a_value(oulad_root):
    ad = OULADAdapter(root=oulad_root)
    ev = ad.load().events.df
    score = ev[ev["canonical_type"] == CanonicalType.SCORE.value]
    assert score["value"].dtype.kind == "f"
    sid = "200_AAA_2013J"
    # the '?' score is absent, but the submission it belongs to still happened
    assert score[score["student_id"] == sid].empty
    sub = ev[(ev["canonical_type"] == CanonicalType.SUBMISSION.value) & (ev["student_id"] == sid)]
    assert len(sub) == 1
    t3 = ad.tier3_frame().set_index("student_id")
    assert pd.isna(t3.loc["100_AAA_2013J", "imd_band"])


def test_oulad_repeat_enrolments_are_separate_trajectories(oulad_root):
    ad = OULADAdapter(root=oulad_root)
    out = ad.load()
    oc = out.outcomes.df
    assert oc["student_id"].is_unique
    assert {"200_AAA_2013J", "200_AAA_2014J"} <= set(oc["student_id"])
    ev = out.events.df
    beh = ev[(ev["channel"] == "behavior") & (ev["student_id"] == "200_AAA_2014J")]
    assert beh["value"].sum() == 7, "2014J clicks must not merge into the 2013J enrolment"
    assert set(beh["context_id"]) == {"AAA_2014J"}
    # the person link survives for tier-3 analysis
    t3 = ad.tier3_frame()
    assert (t3["id_student"] == 200).sum() == 2


def test_oulad_pre_start_withdrawal_is_excluded_and_counted(oulad_root):
    ad = OULADAdapter(root=oulad_root)
    out = ad.load()
    assert "300_AAA_2013J" not in set(out.outcomes.df["student_id"])
    assert "300_AAA_2013J" not in set(out.events.df["student_id"])
    assert ad.exclusions == {
        "withdrew_before_start": 1,
        "withdrawn_without_date": 0,
        "unregistered_but_not_withdrawn": 1,
        "withdrawn_after_module_end": 1,
    }
    assert "500_AAA_2013J" not in set(out.outcomes.df["student_id"])
    oc = out.outcomes.df.set_index("student_id")
    assert oc.loc["400_AAA_2013J", "event_week"] == 4
    assert bool(oc.loc["400_AAA_2013J", "event_observed"])
    assert (out.outcomes.df["event_week"].dropna() >= 0).all()


def test_oulad_ouelluminate_is_mapped(oulad_root):
    ev = OULADAdapter(root=oulad_root).load().events.df
    s100 = ev[(ev["student_id"] == "100_AAA_2013J") & (ev["channel"] == "behavior")]
    forum = s100[s100["canonical_type"] == CanonicalType.FORUM.value]
    assert forum["value"].sum() == 7  # 5 forumng + 2 ouelluminate


def test_oulad_unknown_activity_type_raises(oulad_root):
    from student_twin.adapters.oulad import UnmappedActivityType

    vle = oulad_root / "vle.csv"
    vle.write_text(vle.read_text() + "4,AAA,2013J,hologram,?,?\n", encoding="ascii")
    with pytest.raises(UnmappedActivityType, match="hologram"):
        OULADAdapter(root=oulad_root).load()
