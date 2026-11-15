-- Migration 005 rebuilt job_skills, which dropped the skill lookup index from 001.
CREATE INDEX job_skills_skill ON job_skills(skill_id);
