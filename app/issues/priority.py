"""Generation-impact triage; separate from severity, ETC and ticket lifecycle."""
from datetime import timedelta, timezone

GENERATION_EQUIPMENT = (
    'inverter', 'inverters', 'inv', 'string', 'strings', 'solar pv module', 'solar pv modules',
    'pv module', 'pv modules', 'solar module', 'module', 'modules', 'grid side tripping and voltage issue',
    'grid', 'gss', 'gss visit', 'gss / switchyard', 'transmission line', 'tx line', 'transmission',
    'vcb', 'vcb panel', 'vcb - gss side', 'idt', 'idt transformer', 'transformer', 'inverter duty transformer',
    'ht panel', 'switchyard', 'accb', 'accb panel', 'acdb', 'acdb panel', 'dcdb', 'scb', 'four pole', 'four pole equipment',
)
GRID_EQUIPMENT = ('grid side tripping and voltage issue', 'grid')
FUTURE_EQUIPMENT = ('aux tx', 'aux. tx', 'aux transformer', 'aux. transformer', 'auxiliary transformer', 'auxiliary tx', 'aux. transformer + acdb', 'la', 'lightning arrester', 'earth pit', 'earth pits', 'earthing', 'earthing system', 'water pipeline', 'water pipe line', 'water pump', 'water pipeline and motor', 'water pipe line and motor', 'water system', 'motor', 'vegetation')
LOW_EQUIPMENT = ('communication', 'communication system', 'scada', 'rms', 'com100', 'wms', 'weather station', 'weather monitoring system', 'weather station & ups', 'module cleaning', 'modules cleaning', 'module washing', 'module cleaning / washing', 'washing', 'cleaning')
ERECTION_EQUIPMENT = ('mms', 'mms and modules tightness', 'module mounting structure', 'module mounting structure (mms)', 'structure', '4 pole structure', 'erection', 'erection issue', 'erection issues', 'civil works', 'civil work', 'foundation', 'installation')
MANUAL_EQUIPMENT = ('cctv', 'street light', 'streetlight', 'street lights', 'streetlights')
LOSS_TERMS = ('breakdown', 'not generating', 'generation stopped', 'zero generation', 'no generation', 'not running', 'grid outage', 'grid failure', 'grid tripping', 'inverter trip', 'inverter down', 'string down', 'string failure', 'mccb trip', 'breaker trip')
LOW_TERMS = ('communication', 'comms', 'scada', 'telemetry', 'data logger', 'datalogger', 'low generation', 'underperformance', 'derating', 'derate', 'low output', 'reduced generation', 'low power', 'soiling', 'shading')
ERECTION_TERMS = ('erection', 'installation defect', 'installation issue', 'foundation defect', 'mounting structure', 'module tightness', 'modules tightness', 'structural defect', 'alignment defect')
ESCALATION_HOURS = {1: 48, 2: 72, 3: 96, 4: 120, 5: 168}


def manual_allowed(equipment):
    return (equipment or '').strip().lower() in MANUAL_EQUIPMENT


def priority_for(equipment, severity=None, override=None, *, running=None, subcategory=None, impact=None):
    equipment = (equipment or '').strip().lower()
    fault = (subcategory or '').strip().lower()
    impact = (impact or '').strip().lower()
    generation = equipment in GENERATION_EQUIPMENT or equipment.startswith('4 pole')
    # An observed generation breakdown outranks a communication/erection label.
    # Severity remains independent: a critical safety ticket is not automatically lost generation.
    if manual_allowed(equipment) and type(override) is int and override in ESCALATION_HOURS:
        return override
    if impact in ('generation loss', 'actual generation loss') or (generation and running is False):
        return 1
    if impact == 'low generation' or (equipment not in MANUAL_EQUIPMENT and (equipment in LOW_EQUIPMENT or any(t in fault for t in LOW_TERMS))):
        return 3
    if equipment in ERECTION_EQUIPMENT or any(t in fault for t in ERECTION_TERMS):
        return 5
    if impact == 'future generation loss':
        return 2
    if generation and running is not True and (equipment in GRID_EQUIPMENT or any(t in fault for t in LOSS_TERMS)):
        return 1
    if generation or equipment in FUTURE_EQUIPMENT:
        return 2
    return 4


def escalation_due(created_at, priority):
    if created_at is None:
        return None
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    return created_at + timedelta(hours=ESCALATION_HOURS[priority])
