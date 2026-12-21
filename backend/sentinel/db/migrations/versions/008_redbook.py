"""Salon hours, Red Book catalog, incident evidence and review history."""

import json

import sqlalchemy as sa
from alembic import op

revision = "008"
down_revision = "007"
branch_labels = None
depends_on = None

TIMESTAMP = sa.DateTime(timezone=True)
ALERT_COLUMNS = (
    sa.Column("remark_code", sa.String(64)),
    sa.Column("chapter", sa.String(128)),
    sa.Column("source_ref", sa.String(255)),
    sa.Column("title", sa.String(255)),
    sa.Column("action", sa.Text),
    sa.Column("score_penalty", sa.Integer, nullable=False, server_default="0"),
    sa.Column("zone_id", sa.String(64)),
    sa.Column("zone_name", sa.String(255)),
    sa.Column("vlm_verdict", sa.JSON),
    sa.Column("snapshot_url", sa.String(255)),
    sa.Column("snapshot_key", sa.String(32)),
    sa.Column("status", sa.String(24), nullable=False, server_default="new"),
    sa.Column("acknowledged_at", TIMESTAMP),
    sa.Column("acknowledged_by", sa.String(128)),
    sa.Column("resolved_by", sa.String(128)),
    sa.Column("resolved_at", TIMESTAMP),
    sa.Column("resolution_note", sa.Text),
    sa.Column("escalated_level", sa.Integer, nullable=False, server_default="0"),
    sa.Column("last_seen_at", TIMESTAMP),
    sa.Column("ended_at", TIMESTAMP),
    sa.Column("active_key", sa.String(64)),
    sa.Column("source_event_id", sa.String(64)),
)


def seed_rules(table) -> None:
    greeting = "Глава 3 — Встреча гостя"
    reception = ["entrance", "reception"]
    visual = [
        ("RB-CH3-STANDING", greeting, "§ 3.1, п. 3, с. 11", "Встреча стоя",
         "При появлении гостя администратор, возможно, сидит.",
         "Проверьте момент встречи у входа.", reception),
        ("RB-CH3-WAI", greeting, "§ 3.1, п. 3, с. 11 · гл. 15, п. 13, с. 45",
         "Приветствие «вай»", "Короткий жест может оказаться между снимками.",
         "Проверьте приветствие лично.", reception),
        ("RB-CH3-UNIFORM", "Глава 1 — Внешний вид", "§ 1.2, пп. 1 и 7, с. 5–6 · гл. 15, п. 8, с. 45",
         "Форма администратора", "Возможное несоответствие формы.",
         "Уточните роль сотрудника и допустимые сезонные варианты одежды.", reception),
        ("RB-CH3-PHONE", "Локальная проверка", "Гл. 15, п. 20, с. 46 касается только мастера",
         "Телефон при госте", "В кадре может быть телефон. Назначение устройства неизвестно.",
         "Проверьте контекст и локальную политику салона.", reception),
        ("RB-CH3-DESK", "Глава 12 — Порядок в салоне", "Гл. 12, п. 5, с. 39 · § 11.2, п. 2, с. 36",
         "Порядок на стойке", "На стойке возможны видимые загрязнения.",
         "Осмотрите стойку и при необходимости уберите её.", ["reception"]),
        ("RB-CH6-TEA", "Глава 6 — После процедуры", "Гл. 6, п. 1, с. 18 · гл. 15, п. 22, с. 45",
         "Чай после процедуры", "На столе не видно чая.",
         "Уточните этап визита, загрузку салона и время ожидания.", ["waiting"]),
    ]
    rows = [
        dict(code="RB-CH3-UNATTENDED", chapter=greeting, title="Гость без встречи",
             source_ref="§ 3.1, пп. 2, 3 и 6, с. 11", enabled=True,
             description="Рядом с гостем не видно сотрудника дольше порога зоны.",
             action_hint="Подойдите к гостю. Уточните, нужна ли помощь или его уже встретили.",
             severity="critical", score_penalty=15, detector_type="timer",
             zone_types=[*reception, "waiting"], params_json={}, schedule_policy="working_hours"),
        # Existing codes are stable API identifiers, even where the chapter changed.
        dict(code="RB-CH11-RECEPTION-EMPTY", chapter="Глава 17 — Контроль ресепшена",
             source_ref="§ 17.3, п. 2, с. 52", enabled=True,
             title="Ресепшен без присмотра", description="В зоне стойки не видно сотрудников.",
             action_hint="Проверьте, остался ли мастер на подмене. Если нет, вернитесь к стойке.",
             severity="high", score_penalty=5, detector_type="timer",
             zone_types=["reception", "custom", "service", "waiting", "entrance"],
             params_json={}, schedule_policy="working_hours"),
    ]
    # Visual checks are provisional, with no automatic penalties in the pilot.
    for code, chapter, ref, title, description, action, zones in visual:
        rows.append(dict(code=code, chapter=chapter, source_ref=ref, title=title,
                         enabled=code != "RB-CH3-PHONE", description=description,
                         action_hint=action, severity="medium", score_penalty=0, detector_type="vlm",
                         zone_types=zones, params_json={}, schedule_policy="working_hours"))
    if op.get_context().as_sql:
        for row in rows:
            for field in ("zone_types", "params_json"):
                row[field] = op.inline_literal(json.dumps(row[field]))
    op.bulk_insert(table, rows, multiinsert=False)


def upgrade() -> None:
    schedule = json.dumps({str(day): [["10:00", "22:00"]] for day in range(7)})
    op.add_column("tenants", sa.Column("timezone", sa.String(64), nullable=False, server_default="Europe/Moscow"))
    op.add_column("tenants", sa.Column("schedule", sa.JSON, nullable=False, server_default=schedule))
    op.add_column("tenants", sa.Column("closed", sa.Boolean, nullable=False, server_default="false"))

    rules = op.create_table(
        "redbook_rules",
        sa.Column("code", sa.String(64), primary_key=True),
        sa.Column("chapter", sa.String(128), nullable=False),
        sa.Column("source_ref", sa.String(255), nullable=False),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default="true"),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("description", sa.Text, nullable=False),
        sa.Column("action_hint", sa.Text, nullable=False),
        sa.Column("severity", sa.String(16), nullable=False),
        sa.Column("score_penalty", sa.Integer, nullable=False),
        sa.Column("detector_type", sa.String(16), nullable=False),
        sa.Column("zone_types", sa.JSON, nullable=False),
        sa.Column("params_json", sa.JSON, nullable=False),
        sa.Column("schedule_policy", sa.String(32), nullable=False),
    )
    seed_rules(rules)
    op.create_table(
        "tenant_rule_configs",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("tenant_id", sa.String(36), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("code", sa.String(64), sa.ForeignKey("redbook_rules.code", ondelete="CASCADE"), nullable=False),
        sa.Column("camera_id", sa.String(64), sa.ForeignKey("cameras.id", ondelete="CASCADE")),
        sa.Column("enabled", sa.Boolean, nullable=False),
        sa.Column("params_json", sa.JSON, nullable=False),
    )
    op.create_index("uq_rule_camera", "tenant_rule_configs", ["tenant_id", "code", "camera_id"], unique=True)
    op.create_index("uq_rule_salon", "tenant_rule_configs", ["tenant_id", "code"],
                    unique=True, postgresql_where=sa.text("camera_id IS NULL"))

    for column in ALERT_COLUMNS:
        op.add_column("alerts", column)
    op.create_unique_constraint("uq_alerts_active_key", "alerts", ["active_key"])
    op.create_unique_constraint("uq_alerts_source_event", "alerts", ["source_event_id"])
    op.create_index("ix_alerts_by_rule", "alerts", ["tenant_id", "remark_code", "created_at"])
    op.execute("UPDATE alerts SET status = 'acknowledged' WHERE acknowledged")
    op.execute("""
        UPDATE alerts a SET remark_code = r.code, chapter = r.chapter, title = r.title,
            source_ref = r.source_ref,
            action = r.action_hint, severity = r.severity, score_penalty = r.score_penalty,
            last_seen_at = a.created_at, ended_at = a.created_at
        FROM redbook_rules r
        WHERE (a.type = 'client.unattended' AND r.code = 'RB-CH3-UNATTENDED')
           OR (a.type = 'staff.absent' AND r.code = 'RB-CH11-RECEPTION-EMPTY')
    """)
    op.create_table(
        "alert_reviews",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("alert_id", sa.Integer, sa.ForeignKey("alerts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("actor", sa.String(128), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("note", sa.Text),
        sa.Column("reviewed_at", TIMESTAMP, nullable=False),
    )
    op.create_index("ix_alert_reviews_alert_id", "alert_reviews", ["alert_id"])


def downgrade() -> None:
    op.drop_table("alert_reviews")
    op.drop_index("ix_alerts_by_rule", table_name="alerts")
    op.drop_constraint("uq_alerts_active_key", "alerts")
    op.drop_constraint("uq_alerts_source_event", "alerts")
    op.execute("UPDATE alerts SET severity = 'high' WHERE type = 'client.unattended'")
    for column in reversed(ALERT_COLUMNS):
        op.drop_column("alerts", column.name)
    op.drop_table("tenant_rule_configs")
    op.drop_table("redbook_rules")
    for field in ("closed", "schedule", "timezone"):
        op.drop_column("tenants", field)
