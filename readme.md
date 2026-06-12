# 📊 Resumatch — AI Resume Matcher

An AI-powered Applicant Tracking System built with **Flask + Gemini AI**. Supports both job seekers looking to improve their resume and recruiters who need to batch-screen candidates fast.

---

## 🖼️ Screenshots

### Job Seeker — Resume Report
> AI-generated match score (65%), readability score, keyword breakdown chart, and a personalised candidate summary with improvement tips.

![Job Seeker Resume Report](screenshots/job_seeker_resume_report.png)

### Job Seeker — Keyword & Skill Match
> Side-by-side view of 19 matched skills vs 13 missing keywords, plus a full ATS quality checklist with rule-based pass/fail checks.

![Job Seeker Skill Match](screenshots/job_seeker_skill_match.png)

### Recruiter Batch Report
> 3 resumes screened and ranked by fit score — top candidate at 75%, with batch skill summary and one-click CSV export.

![Recruiter Batch Report](screenshots/recruiter_batch_report.png)

### NLP Version
> spaCy-powered offline extraction of education, experience, and all skills — no API key needed.

![NLP Version](screenshots/nlp_version.png)

### Create Resume
> AI Resume Builder with live preview, multiple sections, and downloadable ATS-formatted output.

![Create Resume](screenshots/create_resume.png)

### Company Analysis
> LinkedIn-sourced company profile for Stripe — employees, followers, open roles, about section, and similar companies.

![Company Analysis](screenshots/company_analysis.png)

### Admin Portal
> Dashboard showing 4 total analyses, 60% average score, top 10 matched skills, and a recent analyses log with timestamps.

![Admin Portal](screenshots/admin_portal.png)

---

## ✨ Features

- **Job Seeker Analysis** — Upload your resume (PDF/DOCX), paste a job description, and get an AI-scored match report with missing keywords, skill gaps, and improvement tips
- **Recruiter Batch Screening** — Upload up to 20 resumes at once; candidates are automatically ranked by fit score and exportable as CSV
- **NLP Version** — spaCy-based offline analysis: extracts skills, education, and experience without any AI API call
- **Create Resume** — AI-assisted resume builder
- **Company Analysis** — Research companies before applying or hiring
- **Admin Portal** — Dashboard with total analyses, average scores, top matched skills, and a full paginated log of every analysis run
- **Bring Your Own API Key** — Users paste their own Gemini API key; it's saved in `localStorage` and never stored on the server

---

## 🛠️ Tech Stack

| Layer | Technology |
|---|---|
| Backend | Python 3, Flask, Flask-SQLAlchemy |
| Database | SQLite (`instance/site.db`) |
| AI | Google Gemini 2.5 Flash Lite |
| NLP | spaCy, pyresparser |
| Frontend | Vanilla JS, Chart.js, Jinja2 |
| Styling | Custom CSS (CSS variables, responsive) |

---

## 📁 Project Structure

```
resumatch/
│
├── app.py                  # Main Flask app, all routes
├── gemini_utils.py         # Gemini API wrapper
├── linkedin_scraper.py     # Company research utility
│
├── templates/
│   ├── _layout.html        # Base layout with nav
│   ├── index.html          # Job Seeker + Recruiter tabs
│   ├── nlp_version.html    # NLP analysis page
│   ├── create_resume.html  # Resume builder
│   ├── company_analysis.html
│   ├── admin.html          # Admin portal
│   └── login.html
│
├── static/
│   └── style.css
│
├── instance/
│   └── site.db             # SQLite database (auto-created)
│
└── screenshots/            # README screenshots (add yours here)
```

---

## 🚀 Getting Started

### 1. Clone the repository

```bash
git clone https://github.com/YOUR_USERNAME/resumatch.git
cd resumatch
```

### 2. Create a virtual environment

```bash
python -m venv .venv

# Windows
.venv\Scripts\activate

# Mac / Linux
source .venv/bin/activate
```

### 3. Install dependencies

```bash
pip install flask flask-sqlalchemy google-generativeai spacy pyresparser PyPDF2 python-docx
python -m spacy download en_core_web_sm
```

### 4. Run the app

```bash
python app.py
```

Open `http://127.0.0.1:5000` in your browser.

> **Gemini API Key** — You don't need to configure anything on the server. Each user pastes their own key directly in the Job Seeker or Recruiter tab. The key is saved in browser `localStorage`.  
> Get a free key at [aistudio.google.com](https://aistudio.google.com/app/apikey)

---

## 🔐 Admin Portal

| Field | Default |
|---|---|
| Email | `admin@example.com` |
| Password | `admin123` |

> ⚠️ Change these in `app.py` before deploying publicly.

---

## 🗄️ Clearing the Database

**Option A — Delete the file (full reset):**
```bash
del instance\site.db        # Windows
rm instance/site.db         # Mac / Linux
```
Restart the app and it will recreate the DB automatically.

**Option B — Clear logs only (keep table structure):**
```bash
python -c "from app import app, db, AnalysisLog; app.app_context().push(); db.session.query(AnalysisLog).delete(); db.session.commit(); print('Cleared')"
```

---

## 📄 License

MIT License — free to use, modify, and distribute.