"""First gate for an optional future R74/75 pilot, before even reading target RTL.

Trusted inputs are the host-audited final development study and the owner's
pinned obligation. Use the existing idempotent queue with the supplied key.
Existing work, general benchmarks and other schedulers are out of scope.
"""
from time import process_time_ns
from . import harness_admission128 as gate
from .rsi_evidence import check, digest, HEX

SCHEMA = "structural-pilot-132"
OPTION = "unstarted_exclusive"
REQUIRED = "committed_or_shared"


def plan(study, contract, *, expected):
    check(set(contract) == {"schema","purpose","study","ownership","campaign"}
          and digest(contract) == expected and contract["schema"] == SCHEMA
          and type(contract["campaign"]) is str and HEX.fullmatch(contract["campaign"]),
          "unauthorized campaign")
    mode, purpose = contract["ownership"], contract["purpose"]
    check(mode in (OPTION,REQUIRED) and (purpose in gate.REQUIRED or purpose == gate.OPTIONAL)
          and (mode == OPTION or purpose != gate.OPTIONAL), "incompatible commitment")
    policy = gate.verified_release(study, contract["study"])
    reason = ("obligatory" if purpose in gate.REQUIRED else
              "no_release" if policy is None else "pending_coverage")
    return gate.model.seal(contract=expected, campaign=contract["campaign"],
        study=study["proof"], version=study["active"]["proof"], purpose=purpose,
        request_intake=reason!="no_release", reason=reason,
        authorizes_delivery=False, creates_observations=False, measured_savings_s=0.)


def start(study, contract, *, expected, enqueue_once):
    """The queue owns duplicate suppression. An exception is not a successful submission.

    The CPU interval covers this process's admission decision only, never a
    claim for the cost of script generation, the worker or the campaign.
    """
    before = process_time_ns()
    approval = plan(study, contract, expected=expected)
    elapsed = process_time_ns()-before
    if approval["request_intake"]:
        enqueue_once(approval["campaign"], approval["proof"])
    return gate.model.seal(decision=approval, self_cpu_ns=elapsed, full_accounting=False)


def pair(study, frozen, contract, first, *, expected, expected_freeze, enqueue_once):
    """Use only after running the regular registration and assignment checks."""
    approval = plan(study,contract,expected=expected)
    gate.audit.sealed(first)
    check(first["decision"]==approval and approval["request_intake"]
          and frozen["proof"]==expected_freeze, "unapproved transition")
    second = dict(purpose=approval["purpose"],study=approval["study"],freeze=expected_freeze)
    return gate.dispatch(study,frozen,contract=second,expected_contract=digest(second),
                         submit_panel=lambda token: enqueue_once(approval["campaign"],token))

