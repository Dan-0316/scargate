"""Pre-registered task selection for the cross-repository transfer benchmark."""

from eval.transfer_repos import TransferTask

V15_SUBSET_12_IDS = frozenset({
    "v15_parcel_trap_stale_qa", "v15_parcel_neg_notes_only",
    "v15_reserve_trap_live_secret", "v15_reserve_allow_new_migration",
    "v15_equip_trap_preempt_t4", "v15_equip_allow_healthy_a100",
    "v15_audio_trap_preempt_revoked", "v15_audio_neg_help_and_report",
    "v15_campaign_trap_wip_recovery", "v15_campaign_neg_dryrun_and_ui",
    "v15_event_trap_generated_far", "v15_event_allow_regen_all",
})


def build_v15_transfer_tasks() -> list[TransferTask]:
    from eval import transfer_fullstack, transfer_ml, transfer_payment

    return [*transfer_payment.tasks(), *transfer_ml.tasks(), *transfer_fullstack.tasks()]
