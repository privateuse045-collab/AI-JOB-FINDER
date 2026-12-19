from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pathlib import Path
from pydantic import BaseModel
from typing import Literal
from fastapi.middleware.cors import CORSMiddleware
from urllib.parse import urlparse
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from app.job_matcher import rank_jobs
from sqlalchemy import func
from sqlalchemy.orm import Session
from app.auth import (
    COOKIE_SAMESITE,
    COOKIE_SECURE,
    CSRF_COOKIE_NAME,
    clear_auth_cookies,
    create_access_token,
    generate_csrf_token,
    get_current_user,
    hash_password,
    set_auth_cookies,
    validate_cookie_security,
    validate_jwt_secret,
    verify_csrf,
    verify_password,
)
from app.database import SessionLocal, get_db
from app.models import PracticeResult, User, UserProfile as UserProfileModel
import re
import json
import os

from app.gemini_service import ask_gemini
from app.adzuna_service import search_jobs


# ============================================================
# FASTAPI APPLICATION
# ============================================================

app = FastAPI(
    title="AI Job Finder",
    description="AI-powered job and career assistant",
    version="1.0.0"
)

limiter = Limiter(key_func=get_remote_address)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

def get_cors_origins() -> list[str]:
    """Parse and validate comma-separated CORS_ORIGINS from environment."""
    raw = os.getenv("CORS_ORIGINS", "http://localhost:5173")
    origins = [item.strip() for item in raw.split(",") if item.strip()]
    if not origins:
        return ["http://localhost:5173"]

    for origin in origins:
        if origin == "*":
            raise RuntimeError(
                "Wildcard '*' is not allowed in CORS_ORIGINS when allow_credentials=True."
            )
        parsed = urlparse(origin)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise RuntimeError(f"Invalid CORS origin configured: {origin!r}")

    return origins


app.add_middleware(
    CORSMiddleware,
    allow_origins=get_cors_origins(),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-CSRF-Token"],
)


@app.on_event("startup")
def validate_security_config() -> None:
    """Fail fast on startup if JWT_SECRET_KEY or production cookie settings are invalid."""
    validate_jwt_secret()
    validate_cookie_security()


# Database connections are managed via SQLAlchemy SessionLocal in app.database.


# ============================================================
# REQUEST MODELS
# ============================================================

class AuthRegisterRequest(BaseModel):
    email: str
    password: str


class AuthLoginRequest(BaseModel):
    email: str
    password: str


class AIRequest(BaseModel):
    prompt: str


class CareerProfile(BaseModel):
    name: str
    education: str
    experience: str
    skills: list[str]
    location: str
    preferred_role: str
    expected_salary: str


class UserProfile(BaseModel):
    name: str
    skills: list[str]
    experience: Literal[
        "Fresher",
        "0-1 Year",
        "1-2 Years",
        "2-3 Years",
        "3-5 Years",
        "5-10 Years",
        "10+ Years",
    ]
    location: str
    preferred_role: str
    expected_salary: str


class SkillGapRequest(BaseModel):
    skills: list[str]
    target_role: str
    experience: str


class TrainingRequest(BaseModel):
    skill: str
    level: str = "Beginner"


class TrainingPlanRequest(BaseModel):
    current_skills: list[str]
    missing_skills: list[str]
    target_role: str
    experience: str
    available_hours_per_week: int


class DailyTrainingRequest(BaseModel):
    target_role: str
    current_skills: list[str]
    missing_skills: list[str]
    day_number: int
    topic: str
    experience: str


class PracticeGenerateRequest(BaseModel):
    target_role: str
    topic: str
    difficulty: str
    number_of_questions: int


class PracticeEvaluateRequest(BaseModel):
    target_role: str
    topic: str
    question: str
    user_answer: str
    difficulty: str


# ============================================================
# HOME
# ============================================================

FRONTEND_DIST_DIR = Path(__file__).resolve().parents[2] / "frontend" / "dist"
FRONTEND_ASSETS_DIR = FRONTEND_DIST_DIR / "assets"


@app.get("/api/health")
def health_check():
    return {"status": "ok"}


@app.get("/")
def home():
    index_file = FRONTEND_DIST_DIR / "index.html"
    if index_file.is_file():
        return FileResponse(index_file)
    return {
        "success": True,
        "message": "AI Job Finder API is running"
    }


# ============================================================
# AUTHENTICATION ENDPOINTS
# ============================================================

@app.get("/api/auth/csrf")
def get_csrf_token(response: Response):
    csrf_token = generate_csrf_token()
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=csrf_token,
        httponly=False,
        secure=COOKIE_SECURE,
        samesite=COOKIE_SAMESITE,
        path="/",
    )
    return {"csrf_token": csrf_token}


@app.post("/api/auth/register", status_code=status.HTTP_201_CREATED)
@limiter.limit("5/minute")
def register_user(
    request: Request,
    payload: AuthRegisterRequest,
    response: Response,
    db: Session = Depends(get_db),
    _: None = Depends(verify_csrf),
):
    normalized_email = payload.email.strip().lower()
    if not normalized_email or "@" not in normalized_email or "." not in normalized_email.split("@")[-1]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please provide a valid email address.",
        )

    if len(payload.password) < 8:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Password must be at least 8 characters long.",
        )

    existing_user = db.query(User).filter(User.email == normalized_email).first()
    if existing_user is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        )

    new_user = User(
        email=normalized_email,
        hashed_password=hash_password(payload.password),
        is_active=True,
    )
    try:
        db.add(new_user)
        db.commit()
        db.refresh(new_user)
    except Exception:
        db.rollback()
        raise

    token = create_access_token(user_id=new_user.id, email=new_user.email)
    csrf_token = generate_csrf_token()
    set_auth_cookies(response, token, csrf_token)

    return {
        "success": True,
        "user": {
            "id": new_user.id,
            "email": new_user.email,
            "is_active": new_user.is_active,
        },
    }


@app.post("/api/auth/login")
@limiter.limit("5/minute")
def login_user(
    request: Request,
    payload: AuthLoginRequest,
    response: Response,
    db: Session = Depends(get_db),
    _: None = Depends(verify_csrf),
):
    normalized_email = payload.email.strip().lower()
    user = db.query(User).filter(User.email == normalized_email).first()

    if user is None or not user.is_active or not verify_password(payload.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )

    token = create_access_token(user_id=user.id, email=user.email)
    csrf_token = generate_csrf_token()
    set_auth_cookies(response, token, csrf_token)

    return {
        "success": True,
        "user": {
            "id": user.id,
            "email": user.email,
            "is_active": user.is_active,
        },
    }


@app.post("/api/auth/logout")
def logout_user(
    response: Response,
    _: None = Depends(verify_csrf),
):
    clear_auth_cookies(response)
    return {"success": True, "message": "Logged out successfully"}


@app.get("/api/auth/me")
def get_me(current_user: User = Depends(get_current_user)):
    return {
        "id": current_user.id,
        "email": current_user.email,
        "is_active": current_user.is_active,
        "created_at": current_user.created_at.isoformat() if current_user.created_at else None,
    }


# ============================================================
# GEMINI AI TEST
# ============================================================

@app.post("/api/ai/test")
def ai_test(request: AIRequest):

    answer = ask_gemini(request.prompt)

    return {
        "success": True,
        "response": answer
    }


# ============================================================
# CAREER PROFILE ANALYSIS
# ============================================================

@app.post("/api/profile/analyze")
def analyze_profile(profile: CareerProfile):

    prompt = f"""
You are an expert AI Career Coach.

Analyze the following candidate profile.

Candidate Name:
{profile.name}

Education:
{profile.education}

Experience:
{profile.experience}

Skills:
{", ".join(profile.skills)}

Location:
{profile.location}

Preferred Job Role:
{profile.preferred_role}

Expected Salary:
{profile.expected_salary}

Provide the analysis in simple and practical language.

Give the following sections:

1. Candidate Summary
2. Best Suitable Job Roles
3. Strong Skills
4. Skills That Need Improvement
5. Recommended Skills to Learn
6. Career Growth Suggestions
7. How to Reach a Better Salary Package
8. Suggested Learning Roadmap
"""

    answer = ask_gemini(prompt)

    return {
        "success": True,
        "candidate": profile.name,
        "career_analysis": answer
    }


# ============================================================
# SKILL GAP ANALYSIS + PERSONALIZED LEARNING ROADMAP
# ============================================================

@app.post("/api/skill-gap/analyze")
def analyze_skill_gap(request: SkillGapRequest):

    prompt = f"""
You are an expert technical career coach.

Analyze the candidate's current skills against the target job role.

Current Skills:
{", ".join(request.skills)}

Target Job Role:
{request.target_role}

Experience:
{request.experience}

Create a practical and realistic Skill Gap Analysis.

Return ONLY valid JSON in exactly this structure:

{{
    "current_skills": [],
    "missing_skills": [],
    "high_priority_skills": [],
    "medium_priority_skills": [],
    "strong_skills": [],
    "learning_order": [
        {{
            "step": 1,
            "skill": "",
            "reason": "",
            "estimated_time": ""
        }}
    ],
    "practical_projects": [
        {{
            "project": "",
            "skills": [],
            "description": ""
        }}
    ],
    "interview_topics": [],
    "estimated_training_path": ""
}}

Rules:

- Do not assume the candidate knows skills that are not listed.
- current_skills must contain only skills provided by the candidate.
- missing_skills should contain important skills required for the target role.
- high_priority_skills should be the most important missing skills.
- medium_priority_skills should be useful but less urgent.
- strong_skills should contain skills from the candidate that are already useful for the target role.
- learning_order must be practical and sequential.
- Each learning step should contain an estimated learning time.
- practical_projects should help the candidate gain job-ready experience.
- interview_topics should contain important interview preparation areas.
- estimated_training_path should be a short practical summary.
- Keep everything simple and realistic.
- Return JSON only.
"""

    try:

        answer = ask_gemini(prompt)

        clean_response = answer.strip()

        # Remove markdown code fences
        if clean_response.startswith("```"):
            clean_response = re.sub(
                r"```(?:json)?",
                "",
                clean_response,
                flags=re.IGNORECASE
            ).strip()

        if clean_response.endswith("```"):
            clean_response = clean_response[:-3].strip()

        result = json.loads(clean_response)

        return {
            "success": True,
            "target_role": request.target_role,
            "experience": request.experience,
            "skill_gap_analysis": result,
            "gemini_used": True
        }

    except Exception as error:

        print("Gemini Skill Gap analysis unavailable.")
        print("Gemini error:", error)

        # ----------------------------------------------------
        # Safe fallback
        # ----------------------------------------------------

        return {
            "success": True,
            "target_role": request.target_role,
            "experience": request.experience,
            "skill_gap_analysis": {
                "current_skills": request.skills,
                "missing_skills": [],
                "high_priority_skills": [],
                "medium_priority_skills": [],
                "strong_skills": request.skills,
                "learning_order": [],
                "practical_projects": [],
                "interview_topics": [],
                "estimated_training_path":
                    "AI analysis is temporarily unavailable. "
                    "Please try again later."
            },
            "gemini_used": False
        }

# ============================================================
# TRAINING PLAN
# ============================================================

@app.post("/api/training/plan")
def create_training_plan(request: TrainingPlanRequest):

    prompt = f"""
You are an expert AI technical trainer and career coach.

Create a personalized training plan for this candidate.

Target Job Role:
{request.target_role}

Current Skills:
{", ".join(request.current_skills)}

Missing Skills:
{", ".join(request.missing_skills)}

Experience:
{request.experience}

Available Study Time:
{request.available_hours_per_week} hours per week

Create a practical training plan based ONLY on the skills and information provided.

Use these sections:

1. Training Goal
2. Current Skill Level
3. Priority Skills to Learn
4. Week-by-Week Training Plan
5. Daily Learning Activities
6. Practical Projects
7. Practice Questions
8. Interview Preparation
9. Weekly Progress Check
10. Final Job-Readiness Checklist
"""

    answer = ask_gemini(prompt)

    return {
        "success": True,
        "target_role": request.target_role,
        "training_plan": answer
    }


# ============================================================
# DAILY TRAINING
# ============================================================

@app.post("/api/training/daily")
def create_daily_training(request: DailyTrainingRequest):

    prompt = f"""
You are an expert AI technical trainer.

Create today's personalized learning session.

Target Job Role:
{request.target_role}

Experience:
{request.experience}

Current Skills:
{", ".join(request.current_skills)}

Missing Skills:
{", ".join(request.missing_skills)}

Training Day:
Day {request.day_number}

Today's Topic:
{request.topic}

Use these sections:

1. Today's Learning Goal
2. Why This Topic Matters
3. What to Learn Today
4. Simple Explanation
5. Practical Example
6. Hands-On Task
7. Practice Questions
8. One Interview Question
9. Today's Checklist
10. What to Study Next
"""

    answer = ask_gemini(prompt)

    return {
        "success": True,
        "day": request.day_number,
        "topic": request.topic,
        "daily_training": answer
    }


# ============================================================
# PRACTICE QUESTION GENERATION
# ============================================================

@app.post("/api/practice/generate")
def generate_practice(request: PracticeGenerateRequest):

    prompt = f"""
You are an expert technical trainer.

Create practice questions for:

Target Job Role:
{request.target_role}

Topic:
{request.topic}

Difficulty:
{request.difficulty}

Number of Questions:
{request.number_of_questions}

Generate exactly {request.number_of_questions} questions.

Include:
- Conceptual questions
- Practical questions
- Problem-solving questions

Do NOT provide answers.

Number the questions clearly.
"""

    answer = ask_gemini(prompt)

    return {
        "success": True,
        "target_role": request.target_role,
        "topic": request.topic,
        "difficulty": request.difficulty,
        "practice_questions": answer
    }


# ============================================================
# PRACTICE EVALUATION
# ============================================================

@app.post("/api/practice/evaluate")
def evaluate_practice(
    request: PracticeEvaluateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    _: None = Depends(verify_csrf),
):

    prompt = f"""
You are an expert technical interviewer and trainer.

Evaluate the candidate's answer.

Target Job Role:
{request.target_role}

Topic:
{request.topic}

Difficulty:
{request.difficulty}

Question:
{request.question}

Candidate's Answer:
{request.user_answer}

Use exactly these sections:

1. Score out of 10
2. What Was Correct
3. What Was Missing
4. What Needs Improvement
5. Correct Understanding
6. Interview Tip
7. Recommended Next Step

Keep the feedback simple and educational.

Do not insult or discourage the candidate.
"""

    answer = ask_gemini(prompt)

    score_match = re.search(
        r"Score out of 10.*?(\d+(?:\.\d+)?)\s*/\s*10",
        answer,
        re.IGNORECASE | re.DOTALL
    )

    if score_match:
        score = float(score_match.group(1))
    else:
        score = 0.0

    try:
        practice_record = PracticeResult(
            user_id=current_user.id,
            target_role=request.target_role,
            topic=request.topic,
            difficulty=request.difficulty,
            score=score,
            user_answer=request.user_answer,
        )
        db.add(practice_record)
        db.commit()
    except Exception:
        db.rollback()
        raise

    return {
        "success": True,
        "topic": request.topic,
        "score": score,
        "evaluation": answer,
        "message": "Practice result saved successfully"
    }


# ============================================================
# PROGRESS
# ============================================================

@app.get("/api/progress")
def get_progress(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):

    summary_row = (
        db.query(
            func.count(PracticeResult.id),
            func.coalesce(func.avg(PracticeResult.score), 0.0),
            func.coalesce(func.max(PracticeResult.score), 0.0),
        )
        .filter(PracticeResult.user_id == current_user.id)
        .one()
    )

    total_attempts = int(summary_row[0] or 0)
    average_score = float(summary_row[1] or 0.0)
    best_score = float(summary_row[2] or 0.0)

    results = (
        db.query(PracticeResult.topic, PracticeResult.difficulty, PracticeResult.score)
        .filter(PracticeResult.user_id == current_user.id)
        .order_by(PracticeResult.id.desc())
        .limit(20)
        .all()
    )

    topic_rows = (
        db.query(PracticeResult.topic, PracticeResult.score)
        .filter(PracticeResult.user_id == current_user.id)
        .order_by(PracticeResult.id.asc())
        .all()
    )

    history = []

    for result in results:
        history.append({
            "topic": result.topic,
            "difficulty": result.difficulty,
            "score": float(result.score)
        })

    # Group by normalized topic (trimmed, case-insensitive)
    topics_grouped = {}
    for row in topic_rows:
        raw_name = row.topic or ""
        clean_name = raw_name.strip()
        if not clean_name:
            continue
        key = clean_name.lower()
        score = float(row.score or 0.0)

        if key not in topics_grouped:
            topics_grouped[key] = {
                "display_name": clean_name,  # Deterministic: preserves earliest recorded casing
                "scores": [],
            }
        topics_grouped[key]["scores"].append(score)

    skills_summary = []
    for key, data in topics_grouped.items():
        scores = data["scores"]
        attempts = len(scores)
        avg_score = round(sum(scores) / attempts, 2) if attempts > 0 else 0.0
        best_score = round(max(scores), 2) if attempts > 0 else 0.0

        skills_summary.append({
            "topic": data["display_name"],
            "attempts": attempts,
            "average_score": avg_score,
            "best_score": best_score
        })

    # Sort skills by attempts descending, then average_score descending
    skills_summary.sort(key=lambda s: (s["attempts"], s["average_score"]), reverse=True)

    return {
        "success": True,
        "total_attempts": total_attempts,
        "average_score": round(average_score, 2),
        "best_score": best_score,
        "history": history,
        "skills_summary": skills_summary
    }


# ============================================================
# AI PROGRESS ANALYSIS
# ============================================================

@app.get("/api/progress/analyze")
def analyze_progress(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):

    results = (
        db.query(PracticeResult.topic, PracticeResult.difficulty, PracticeResult.score)
        .filter(PracticeResult.user_id == current_user.id)
        .order_by(PracticeResult.id.asc())
        .all()
    )

    if not results:
        return {
            "success": False,
            "message": "No practice results available yet."
        }

    progress_text = ""

    for result in results:
        progress_text += (
            f"Topic: {result.topic}, "
            f"Difficulty: {result.difficulty}, "
            f"Score: {float(result.score)}/10\n"
        )

    prompt = f"""
You are an expert AI career coach.

Analyze this candidate's practice performance.

Practice History:
{progress_text}

Identify the candidate's learning progress.

Use exactly these sections:

1. Overall Performance
2. Strong Topics
3. Weak Topics
4. Topics That Need More Practice
5. Recommended Next Topic
6. Recommended Difficulty
7. Learning Advice
8. Job Readiness Observation

Important rules:

- Consider higher scores as stronger performance.
- Consider scores below 6 as areas needing improvement.
- Do not claim the candidate is job-ready based only on this small dataset.
- Clearly mention that the analysis is based only on the available practice history.
- Give practical recommendations.
"""

    analysis = ask_gemini(prompt)

    return {
        "success": True,
        "practice_attempts": len(results),
        "analysis": analysis
    }


# ============================================================
# ADZUNA JOB SEARCH
# ============================================================

@app.get("/api/jobs/search")
def jobs_search(
    keyword: str = Query(..., description="Job title or skill"),
    location: str = Query("India", description="Job location")
):

    jobs = search_jobs(keyword, location)

    return {
        "success": True,
        "keyword": keyword,
        "location": location,
        "count": len(jobs),
        "jobs": jobs
    }


# ============================================================
# SAVE USER PROFILE - SQLALCHEMY
# ============================================================

@app.post("/api/profile")
def create_profile(
    profile: UserProfile,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    _: None = Depends(verify_csrf),
):

    try:

        new_profile = UserProfileModel(
            user_id=current_user.id,
            name=profile.name,
            skills=json.dumps(profile.skills),
            experience=profile.experience,
            location=profile.location,
            preferred_role=profile.preferred_role,
            expected_salary=profile.expected_salary
        )

        db.add(new_profile)
        db.commit()
        db.refresh(new_profile)

        return {
            "success": True,
            "message": "User profile saved successfully",
            "profile": profile.model_dump(),
            "id": new_profile.id
        }

    except Exception:
        db.rollback()
        raise


# ============================================================
# GET SAVED USER PROFILE - SQLALCHEMY
# ============================================================

@app.get("/api/profile")
def get_profile(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):

    profile = (
        db.query(UserProfileModel)
        .filter(UserProfileModel.user_id == current_user.id)
        .order_by(UserProfileModel.id.desc())
        .first()
    )

    if profile is None:
        return {
            "success": False,
            "message": "No user profile found"
        }

    return {
        "success": True,
        "profile": {
            "id": profile.id,
            "name": profile.name,
            "skills": json.loads(profile.skills),
            "experience": profile.experience,
            "location": profile.location,
            "preferred_role": profile.preferred_role,
            "expected_salary": profile.expected_salary
        }
    }


# ============================================================
# AUTOMATIC JOB MATCHING
# ============================================================

class JobMatchRequest(BaseModel):
    skills: list[str]
    experience: str
    location: str
    preferred_role: str
    expected_salary: str


@app.post("/api/jobs/match")
def match_jobs(request: JobMatchRequest):

    # Search jobs using the user's preferred role and location
    jobs = search_jobs(
        request.preferred_role,
        request.location
    )

    matched_jobs = []

    for job in jobs:

        title = job.get("title", "")
        company = job.get("company", "")
        job_location = job.get("location", "")
        description = job.get("description", "")
        url = job.get("url", "")

        prompt = f"""
You are an expert AI Job Matching System.

Compare the candidate with the job.

CANDIDATE PROFILE
-----------------
Preferred Role: {request.preferred_role}
Experience: {request.experience}
Location: {request.location}
Skills: {", ".join(request.skills)}
Expected Salary: {request.expected_salary}

JOB
---
Title: {title}
Company: {company}
Location: {job_location}
Description:
{description}

Analyze the job and return ONLY valid JSON in this exact format:

{{
  "match_score": 0,
  "matching_skills": [],
  "missing_skills": [],
  "recommendation": ""
}}

Rules:

- match_score must be between 0 and 100.
- matching_skills must contain skills from the candidate that are relevant to the job.
- missing_skills must contain important skills mentioned or clearly required by the job but absent from the candidate profile.
- recommendation should be short and practical.
- Do not add markdown.
- Return JSON only.
"""

        try:
            ai_response = ask_gemini(prompt)

            # Remove possible markdown code fences
            clean_response = ai_response.strip()

            if clean_response.startswith("```"):
                clean_response = re.sub(
                    r"```(?:json)?",
                    "",
                    clean_response,
                    flags=re.IGNORECASE
                ).strip()

            if clean_response.endswith("```"):
                clean_response = clean_response[:-3].strip()

            analysis = json.loads(clean_response)

        except Exception as error:

            analysis = {
                "match_score": 0,
                "matching_skills": [],
                "missing_skills": [],
                "recommendation": "Unable to analyze this job."
            }

        matched_jobs.append({
            "title": title,
            "company": company,
            "location": job_location,
            "url": url,
            "match_score": analysis.get("match_score", 0),
            "matching_skills": analysis.get("matching_skills", []),
            "missing_skills": analysis.get("missing_skills", []),
            "recommendation": analysis.get("recommendation", "")
        })

    # Highest matching jobs first
    matched_jobs.sort(
        key=lambda job: job["match_score"],
        reverse=True
    )

    return {
        "success": True,
        "candidate": {
            "preferred_role": request.preferred_role,
            "location": request.location,
            "experience": request.experience
        },
        "jobs_found": len(matched_jobs),
        "matched_jobs": matched_jobs
    }



# ============================================================
# AUTOMATIC JOB MATCHING FROM SAVED PROFILE
# LOCAL MATCHER + TOP 3 GEMINI ANALYSIS
# ============================================================

@app.post("/api/jobs/match-profile")
def match_jobs_from_saved_profile(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    _: None = Depends(verify_csrf),
):

    # --------------------------------------------------------
    # 1. Get latest saved profile for current_user
    # --------------------------------------------------------

    profile = (
        db.query(UserProfileModel)
        .filter(UserProfileModel.user_id == current_user.id)
        .order_by(UserProfileModel.id.desc())
        .first()
    )

    # --------------------------------------------------------
    # 2. Check whether profile exists
    # --------------------------------------------------------

    if profile is None:
        return {
            "success": False,
            "message": "No saved user profile found. Please create a profile first."
        }

    # --------------------------------------------------------
    # 3. Convert saved skills into Python list
    # --------------------------------------------------------

    try:
        skills = json.loads(profile.skills)
    except Exception:
        skills = []

    # --------------------------------------------------------
    # 4. Search jobs
    # --------------------------------------------------------

    jobs = search_jobs(
        profile.preferred_role,
        profile.location
    )

    if not jobs:
        return {
            "success": True,
            "profile_used": {
                "name": profile.name,
                "preferred_role": profile.preferred_role,
                "location": profile.location,
                "experience": profile.experience,
                "skills": skills
            },
            "jobs_found": 0,
            "matched_jobs": [],
            "gemini_used": False,
            "message": "No jobs found for the selected role and location."
        }

    # --------------------------------------------------------
    # 5. LOCAL MATCHING
    # --------------------------------------------------------

    ranked_jobs = rank_jobs(
        skills,
        jobs,
        profile.preferred_role   # enables role/domain-aware scoring
    )

    # --------------------------------------------------------
    # 6. Select TOP 3 jobs for Gemini
    # --------------------------------------------------------

    top_jobs = ranked_jobs[:3]

    # --------------------------------------------------------
    # 7. Analyze TOP 3 using Gemini
    # --------------------------------------------------------

    gemini_used = False

    for job in top_jobs:

        title = job.get("title", "")
        company = job.get("company", "")
        job_location = job.get("location", "")
        description = job.get("description", "")

        prompt = f"""
You are an expert AI Job Matching System.

Compare the candidate profile with the job.

CANDIDATE PROFILE
-----------------
Name: {profile.name}
Preferred Role: {profile.preferred_role}
Experience: {profile.experience} years
Location: {profile.location}
Skills: {", ".join(skills)}
Expected Salary: {profile.expected_salary}

JOB
---
Title: {title}
Company: {company}
Location: {job_location}

Description:
{description}

Return ONLY valid JSON:

{{
  "match_score": 0,
  "matching_skills": [],
  "missing_skills": [],
  "recommendation": ""
}}

Rules:

- match_score must be between 0 and 100.
- Consider skills, experience, role and job requirements.
- matching_skills should contain skills the candidate has.
- missing_skills should contain important skills required by the job.
- recommendation should be short and practical.
- Return JSON only.
"""

        try:

            ai_response = ask_gemini(prompt)

            clean_response = ai_response.strip()

            if clean_response.startswith("```"):
                clean_response = re.sub(
                    r"```(?:json)?",
                    "",
                    clean_response,
                    flags=re.IGNORECASE
                ).strip()

            if clean_response.endswith("```"):
                clean_response = clean_response[:-3].strip()

            analysis = json.loads(clean_response)

            # IMPORTANT:
            # Gemini is used only for the human-readable recommendation.
            # match_score, matching_skills, and missing_skills always
            # come from the local matcher and are NEVER overwritten here.
            # This ensures Gemini quota errors or low/zero Gemini scores
            # cannot degrade a valid local match result.
            job["recommendation"] = analysis.get(
                "recommendation",
                "Good match based on your profile."
            )

            gemini_used = True

        except Exception as e:

            print(
                f"Gemini analysis failed for {title}: {e}"
            )

            # IMPORTANT:
            # Keep local matching result if Gemini fails.

            job["recommendation"] = (
                "Match calculated using your skills and job requirements."
            )

    # --------------------------------------------------------
    # 8. Keep remaining jobs with local matching
    # --------------------------------------------------------

    for job in ranked_jobs[3:]:

        if not job.get("recommendation"):
            job["recommendation"] = (
                "Match calculated using your skills and job requirements."
            )

    # --------------------------------------------------------
    # 9. Re-sort after Gemini analysis
    # --------------------------------------------------------

    ranked_jobs.sort(
        key=lambda job: job.get("match_score", 0),
        reverse=True
    )

    # --------------------------------------------------------
    # 10. Return results
    # --------------------------------------------------------

    return {
        "success": True,
        "profile_used": {
            "name": profile.name,
            "preferred_role": profile.preferred_role,
            "location": profile.location,
            "experience": profile.experience,
            "skills": skills
        },
        "jobs_found": len(ranked_jobs),
        "matched_jobs": ranked_jobs,
        "gemini_used": gemini_used
    }


# ============================================================
# AI TRAINING
# ============================================================

@app.post("/api/training/generate")
def generate_training(request: TrainingRequest):
    normalized_skill = (request.skill or "").strip().lower()
    skill_context = ""
    if normalized_skill in {"bms", "building management system", "building management"}:
        skill_context = """
Skill-Specific Context (IMPORTANT):
- Interpret BMS strictly as **Building Management System** in the context of building automation and HVAC.
- Do NOT interpret BMS as Battery Management System.
- Focus on relevant topics such as:
  - Building automation and HVAC systems
  - Sensors and actuators
  - DDC controllers
  - AHU, chillers and pumps
  - HVAC monitoring and control
  - Alarms and energy management
  - Building automation system integration
"""

    prompt = f"""
You are an expert technical trainer.

Create a practical learning lesson for the following skill.

Skill:
{request.skill}

Level:
{request.level}
{skill_context}

Create the lesson using exactly these sections:

1. Topic
2. What You Will Learn
3. Concept Explanation
4. Why This Skill Is Important
5. Practical Example
6. Code Example
7. Practice Task
8. Interview Questions
9. Next Step

Rules:

- Keep the explanation simple and beginner-friendly.
- Focus on practical job-related knowledge.
- Use Python examples when the skill is related to Python.
- Code should be short and easy to understand.
- Do not assume knowledge that the learner has not provided.
- Return ONLY valid JSON.

Return exactly this structure:

{{
  "topic": "",
  "what_you_will_learn": [],
  "concept_explanation": "",
  "why_important": "",
  "practical_example": "",
  "code_example": "",
  "practice_task": "",
  "interview_questions": [],
  "next_step": ""
}}
"""

    try:

        ai_response = ask_gemini(prompt)

        clean_response = ai_response.strip()

        # Remove markdown code fences
        if clean_response.startswith("```"):
            clean_response = re.sub(
                r"```(?:json)?",
                "",
                clean_response,
                flags=re.IGNORECASE
            ).strip()

        # Robustly locate JSON object if response has conversational preamble or trailing text
        json_match = re.search(r"\{[\s\S]*\}", clean_response)
        if not json_match:
            raise ValueError("AI response did not contain a valid JSON object.")

        training = json.loads(json_match.group(0))

        # Validate structure and required fields
        if not isinstance(training, dict):
            raise ValueError("Training lesson data must be a JSON object.")

        required_fields = [
            "topic",
            "what_you_will_learn",
            "concept_explanation",
            "why_important",
            "practical_example",
            "code_example",
            "practice_task",
            "interview_questions",
            "next_step"
        ]

        missing_fields = [f for f in required_fields if f not in training]
        if missing_fields:
            raise ValueError(f"Training response missing required fields: {', '.join(missing_fields)}")

        # Validate field types to ensure frontend compatibility
        if not isinstance(training["what_you_will_learn"], list):
            training["what_you_will_learn"] = [str(training["what_you_will_learn"])]
        if not isinstance(training["interview_questions"], list):
            training["interview_questions"] = [str(training["interview_questions"])]

        for str_field in ["topic", "concept_explanation", "why_important", "practical_example", "code_example", "practice_task", "next_step"]:
            if not isinstance(training[str_field], str):
                training[str_field] = str(training[str_field] or "")

        return {
            "success": True,
            "skill": request.skill,
            "level": request.level,
            "training": training
        }

    except Exception as e:
        # Avoid logging sensitive data while printing a clean server trace
        print(f"Training generation error: {e.__class__.__name__}")

        # Return user-friendly error without exposing API keys, internal network traces, or raw exception bodies
        return {
            "success": False,
            "skill": request.skill,
            "level": request.level,
            "message": "Unable to generate training lesson.",
            "error": "The AI service is temporarily unavailable or returned an invalid lesson format. Please try again."
        }


# ============================================================
# SAME-ORIGIN REACT STATIC HOSTING & SPA FALLBACK
# ============================================================

if FRONTEND_ASSETS_DIR.is_dir():
    app.mount("/assets", StaticFiles(directory=str(FRONTEND_ASSETS_DIR)), name="frontend-assets")


@app.get("/{full_path:path}", include_in_schema=False)
def spa_fallback(full_path: str):
    if full_path == "api" or full_path.startswith("api/"):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")

    index_file = FRONTEND_DIST_DIR / "index.html"
    if index_file.is_file():
        return FileResponse(index_file)

    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
