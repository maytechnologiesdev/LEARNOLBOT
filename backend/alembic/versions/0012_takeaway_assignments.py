"""Channel module, Phase 5 (take-away assignments and the next-day review): five new tables and one new column, cm_lesson_plans.practice
(the questions a lesson holds for its take-away). Nothing existing is renamed or removed.

Revision ID: 0012
Revises: 0011
"""
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

UPGRADE_SQL = [
    "ALTER TABLE cm_lesson_plans ADD COLUMN practice JSONB DEFAULT '[]'::jsonb NOT NULL",
    """CREATE TABLE cm_assignments (
        id SERIAL NOT NULL,
        session_id INTEGER NOT NULL,
        chat_id BIGINT NOT NULL,
        day DATE NOT NULL,
        question_count INTEGER NOT NULL,
        generated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        status VARCHAR(10) DEFAULT 'draft' NOT NULL,
        accuracy DOUBLE PRECISION,
        plan JSONB NOT NULL,
        regenerated INTEGER DEFAULT 0 NOT NULL,
        button_posts INTEGER DEFAULT 0 NOT NULL,
        button_posted_at TIMESTAMP WITH TIME ZONE,
        closed_at TIMESTAMP WITH TIME ZONE,
        reviewed_at TIMESTAMP WITH TIME ZONE,
        review JSONB NOT NULL,
        weak_concepts JSONB NOT NULL,
        used_for_day DATE,
        flag_reason TEXT DEFAULT '' NOT NULL,
        created_by VARCHAR(120) DEFAULT 'system' NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_cm_assignments PRIMARY KEY (id),
        CONSTRAINT fk_cm_assignments_session_id_cm_sessions FOREIGN KEY (session_id) REFERENCES cm_sessions (id) ON DELETE CASCADE,
        CONSTRAINT fk_cm_assignments_chat_id_cm_chats FOREIGN KEY (chat_id) REFERENCES cm_chats (chat_id) ON DELETE CASCADE,
        CONSTRAINT uq_cm_assignments_session UNIQUE (session_id),
        CONSTRAINT ck_cm_assignments_status_valid CHECK (status IN ('draft','open','reviewed','cancelled'))
    )""",
    "CREATE INDEX ix_cm_assignments_chat_day ON cm_assignments (chat_id, day)",
    """CREATE TABLE cm_assignment_questions (
        id SERIAL NOT NULL,
        assignment_id INTEGER NOT NULL,
        position INTEGER NOT NULL,
        concept VARCHAR(80) NOT NULL,
        type VARCHAR(24) NOT NULL,
        text TEXT NOT NULL,
        options JSONB NOT NULL,
        correct_answer TEXT NOT NULL,
        marking_rule VARCHAR(12) NOT NULL,
        accepted JSONB NOT NULL,
        explanation TEXT DEFAULT '' NOT NULL,
        wrong_notes JSONB NOT NULL,
        examples JSONB NOT NULL,
        source VARCHAR(10) DEFAULT 'practice' NOT NULL,
        CONSTRAINT pk_cm_assignment_questions PRIMARY KEY (id),
        CONSTRAINT fk_cm_assignment_questions_assignment_id_cm_assignments FOREIGN KEY (assignment_id) REFERENCES cm_assignments (id) ON DELETE CASCADE,
        CONSTRAINT uq_cm_assignment_questions_position UNIQUE (assignment_id, position)
    )""",
    """CREATE TABLE cm_assignment_requests (
        assignment_id INTEGER NOT NULL,
        learner_id BIGINT NOT NULL,
        username_snapshot VARCHAR(64),
        requested_at TIMESTAMP WITH TIME ZONE NOT NULL,
        delivered_at TIMESTAMP WITH TIME ZONE,
        attempts INTEGER DEFAULT 0 NOT NULL,
        last_error TEXT DEFAULT '' NOT NULL,
        CONSTRAINT pk_cm_assignment_requests PRIMARY KEY (assignment_id, learner_id),
        CONSTRAINT fk_cm_assignment_requests_assignment_id_cm_assignments FOREIGN KEY (assignment_id) REFERENCES cm_assignments (id) ON DELETE CASCADE
    )""",
    """CREATE TABLE cm_submissions (
        id SERIAL NOT NULL,
        assignment_id INTEGER NOT NULL,
        learner_id BIGINT NOT NULL,
        started_at TIMESTAMP WITH TIME ZONE NOT NULL,
        submitted_at TIMESTAMP WITH TIME ZONE,
        answered_count INTEGER DEFAULT 0 NOT NULL,
        correct_count INTEGER DEFAULT 0 NOT NULL,
        incorrect_count INTEGER DEFAULT 0 NOT NULL,
        skipped_count INTEGER DEFAULT 0 NOT NULL,
        cursor INTEGER DEFAULT 0 NOT NULL,
        status VARCHAR(12) DEFAULT 'in_progress' NOT NULL,
        result_status VARCHAR(12) DEFAULT '' NOT NULL,
        result_sent_at TIMESTAMP WITH TIME ZONE,
        stats_recorded_at TIMESTAMP WITH TIME ZONE,
        updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_cm_submissions PRIMARY KEY (id),
        CONSTRAINT fk_cm_submissions_assignment_id_cm_assignments FOREIGN KEY (assignment_id) REFERENCES cm_assignments (id) ON DELETE CASCADE,
        CONSTRAINT uq_cm_submissions_learner UNIQUE (assignment_id, learner_id),
        CONSTRAINT ck_cm_submissions_status_valid CHECK (status IN ('in_progress','submitted','reviewed'))
    )""",
    "CREATE INDEX ix_cm_submissions_learner ON cm_submissions (learner_id, status)",
    """CREATE TABLE cm_submission_answers (
        submission_id INTEGER NOT NULL,
        question_id INTEGER NOT NULL,
        answer TEXT,
        is_correct BOOLEAN DEFAULT false NOT NULL,
        skipped BOOLEAN DEFAULT false NOT NULL,
        answered_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_cm_submission_answers PRIMARY KEY (submission_id, question_id),
        CONSTRAINT fk_cm_submission_answers_submission_id_cm_submissions FOREIGN KEY (submission_id) REFERENCES cm_submissions (id) ON DELETE CASCADE,
        CONSTRAINT fk_cm_submission_answers_question_id_cm_assignment_questions FOREIGN KEY (question_id) REFERENCES cm_assignment_questions (id) ON DELETE CASCADE
    )""",
]
DOWNGRADE_SQL = [f"DROP TABLE IF EXISTS {t}" for t in ("cm_submission_answers", "cm_submissions", "cm_assignment_requests", "cm_assignment_questions", "cm_assignments")] + [
    "ALTER TABLE cm_lesson_plans DROP COLUMN IF EXISTS practice",
]


def upgrade() -> None:
    for stmt in UPGRADE_SQL:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWNGRADE_SQL:
        op.execute(stmt)
