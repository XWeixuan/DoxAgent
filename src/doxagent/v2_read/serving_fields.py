"""Projector/API state fields. This is not a mirror of all captured source rows.

Source business repositories and Worker/W3 frozen inputs are never modified.
"""

# Small control and execution records are used by stateful projection and PNL.
CONTROL={
    'source_definitions','ticker_source_bindings','ticker_monitoring_states',
    'poll_states','ir_endpoint_states','v2_ticker_control','v2_control_ack',
    'initialization_repair_incidents','initialization_repair_rounds',
    'te_executions','te_jobs','te_attempts','te_fills','te_events','te_allocations',
    'te_lots','te_lot_adjustments','te_capital_events',
    'article_body_results','poll_runs','poll_captures',
}
CASE_FIELDS={
    'w4_status','w4_result','w4_exemption','w4_error',
    'case_id','runtime_mode','version_pin','trading_date','w1_final','w1_extraction','w2_alignment',
    'w2_alignment_status','w2_alignment_error','w2_contract_version','first_round_tags',
    'orchestration_revision','w2_final','w2_round1','w2_skipped','w3_result',
    'w3_consensus','w3_contract_version','w3_trade_decision','w3_operations_result','w3_operations_status','w3_operations_error',
    'error_code','error_message','updated_at','status',
    # Case detail's existing lifecycle clock needs its recorded stop boundary.
    'created_at','completed_at','decision_completed_at',
}
VALUE_NAMES={
    'policy_authorization_head','policy_watch_applied','policy_watch_validation',
    'policy_authorization_applied','policy_consumptions','policy_consumption_migration',
    'w3_operations_input','w3_global_input','w3_operations_applied',
}


def select(kind,identity,value):
    if value is None or not kind.startswith('native:'):return value
    table=kind[7:]
    if table in {'poll_runs','poll_captures'}:
        from doxagent.message_bus_v2.collection_plane.observability import store_from_environment
        if store_from_environment() is not None:return None
    if table in CONTROL:return value
    if table=='live_deliveries':
        # Only first-discovery anchors and the published identity, never the
        # admission document or worker state. Reuse the existing source index.
        return {k:v for k,v in value.items() if k in {
            'standard_id','first_discovered_at','first_poll_due_at',
            'consumable_at','initial_decision','first_publish_kind',
            'processing_started_at','processing_input_revision'}}
    if table=='runtime_v2_cases':
        result={k:v for k,v in value.items() if k in CASE_FIELDS}
        result['source']={'snapshot':{'ticker':value.get('source',{}).get('snapshot',{}).get('ticker')}}
        result['frozen_inputs']={k:v for k,v in value.get('frozen_inputs',{}).items()
                                 if k in {'policy_watch_followup','w3_execution_state','w4_enabled','closed235'}}
        return result
    if table=='runtime_v2_effects':
        return {**{k:value.get(k) for k in ['case_id','effect_type']}, 'payload':{k:v for k,v in value.get('payload',{}).items() if k=='decision_effective_at'}}
    if table=='runtime_v2_turns':
        return {k:v for k,v in value.items() if k in {'turn_id','case_id','output'}}
    if table=='runtime_v2_w3_cases':
        return {k:v for k,v in value.items() if k in {'case_id','mode','status','ticker','running_mode'}}
    if table=='runtime_v2_candidates':
        return {k:v for k,v in value.items() if k in {'case_id','candidate','provisional_event_id','trading_date','snapshot_version'}}
    if table=='runtime_tasks':
        return {k:v for k,v in value.items() if k in {'id','ticker','kind','status'}}
    if table=='runtime_values':
        namespace=identity.partition(':')[0]
        if namespace not in VALUE_NAMES:return None
        if namespace in {'w3_global_input','w3_operations_input'}:
            return {k:v for k,v in value.items() if k in {'watch','pins'}}
        return value
    if table=='activation_revisions':
        return {k:v for k,v in value.items() if k in {'revision_id','ticker','base_revision','running_mode'}}
    if table=='initialization_runs':
        return {k:v for k,v in value.items() if k in {'initialization_id','ticker','running_mode','status','state_seq','manual_resume_required','error','control_operation_id'}}
    if table=='initialization_nodes':
        return {**{k:v for k,v in value.items() if k in {'key','block','status'}},
                'result':{'quality_annotations':(value.get('result') or {}).get('quality_annotations',[])}}
    if table=='initialization_events':
        if value.get('kind') not in {'node.started','node.settled','native.reconciled','manual.adopt'}:return None
        return {'kind':value['kind'],'created_at':value['created_at'],
                'payload':{'node':value.get('payload',{}).get('node')}}
    if table=='standard_messages':
        return {k:v for k,v in value.items() if k in {
            'standard_message_id','revision','url','title','source_id','binding_id',
            'published_at','publication_time_basis','collected_at','normalized_at','body_ref','metadata',
            'source_name','source','publisher_name','resolved_domain',
        }}
    if table=='stream_items':
        return {k:v for k,v in value.items() if k in {'stream_item_id','ticker','published_at','stream_offset'}}
    return None
