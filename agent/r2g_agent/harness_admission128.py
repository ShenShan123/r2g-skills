"""Admission for an optional new experiment, never for a running repair.

The caller is the trusted experiment owner, after the ordinary study, family
and assignment verifiers. Both policies must belong to the same frozen R75
structural scheduler. Other policies cannot be compared by action name alone.
"""
import re
from . import harness_assets74 as model, harness_audit52 as audit
from .rsi_evidence import check, digest

REQUIRED = frozenset(("registered", "replication", "cost_measurement", "monitor"))
OPTIONAL = "new_optional_quality_pilot"


def verified_release(study, expected_study):
    """Caller verifies original R74 study inputs. Recheck phase decisions before spending."""
    audit.sealed(study)
    check(study["proof"] == expected_study and study["schema"] == model.SCHEMA
          and study["complete"] is True and study["pending"] == []
          and set(study["closed"]) == set(model.SPLITS), "unsettled study")
    rows = study["rows"]
    families = set()
    for tag,r in rows.items():
        check(r["tag"] == tag and r["phase"] in model.SPLITS and type(r["family"]) is str
              and type(r["order"]) is int and r["complete"] is True, "wrong witness")
        family = re.sub("[^a-z0-9]", "", r["family"].casefold())
        check(family and family not in families, "unconfirmed independent families")
        families.add(family)
    check(model.costs(list(rows.values())) == study["costs"], "changed study totals")
    active = study["active"]
    audit.sealed(active)
    prior = None
    for phase, indices in model.SPLITS.items():
        selected = [x for x in study["rows"].values() if x["phase"] == phase]
        for x in selected:
            audit.sealed(x)
        recomputed = model.close(phase, study["baseline"], sorted(selected,key=lambda x:x["order"]), prior)
        check(recomputed == study["closed"][phase], "different release decision")
        prior = recomputed["next_version"]
    fixed = study["baseline"]
    check(fixed == model.KEYS[0] and active == (prior or model.anchor(fixed)), "unconfirmed version")
    return prior


def admission(study, freeze, *, purpose, expected_study, expected_freeze):
    """No results argument. Keep both sides of every pair or decline the entire new pilot."""
    check(purpose in REQUIRED or purpose == OPTIONAL, "undeclared experimental obligation")
    prior = verified_release(study, expected_study)
    active, fixed = study["active"], study["baseline"]
    audit.sealed(freeze)
    check(freeze["study"] == expected_study and freeze["proof"] == expected_freeze
          and freeze["schema"] == "R75-paired-v1" and freeze["deployed"] == active["proof"]
          and freeze["cores"] == 4 and freeze["limit"] == model.LIMIT
          and 0 < len(freeze["rows"]) <= 24, "wrong or unsettled scheduler")
    changed = []
    for tag,row in freeze["rows"].items():
        action = active["selected"] if active["mechanism"] == row["mechanism"] else fixed
        check(row["tag"] == tag and row["arms"] == dict(G=fixed,H=action)
              and row["batch"] in (1,2) and row["first"] in ("G","H"), "different paired actions")
        if action != fixed:
            changed.append(tag)
    reason = ("obligatory" if purpose in REQUIRED else
              "no_release" if not prior else
              "no_matching_action" if not changed else "contrast_available")
    issue = reason in ("obligatory","contrast_available")
    return model.seal(schema="r2g-contrast-admission-128",purpose=purpose,study=study["proof"],
                      freeze=freeze["proof"],version=active["proof"],reason=reason,
                      different=sorted(changed),registered_pairs=len(freeze["rows"]),
                      dispatch_entire_panel=issue, skip_individual_pairs=False,
                      authorizes_delivery=False, creates_observations=False)


def dispatch(study, freeze, *, contract, expected_contract, submit_panel):
    """Call the existing whole-panel launcher once. Only the owner can issue a contract.

    The launcher's usual locks, deduplication and resource checks still apply.
    A product deployment or any paid/registered trial must use a required purpose.
    """
    check(digest(contract)==expected_contract and set(contract)=={"purpose","study","freeze"},
          "unknown experiment contract")
    result = admission(study, freeze, purpose=contract["purpose"],
                       expected_study=contract["study"], expected_freeze=contract["freeze"])
    if result["dispatch_entire_panel"]:
        submit_panel(result["freeze"])
    return result
