import os
import json
import re
# import google.generativeai as genai # <-- Removed
import docx2txt
import PyPDF2 as pdf
import textstat
import io  # Added for CSV
import csv  # Added for CSV
from flask import (
    Flask, render_template, request, redirect, url_for, session, flash, Response
)
from werkzeug.utils import secure_filename
from flask_sqlalchemy import SQLAlchemy
from datetime import datetime
from collections import Counter

# --- NEW: Import AI functions from separate file ---
from gemini_utils import get_prompt, generate_response

# --- Imports for NLP Version ---
# pyresparser is NOT used — it is incompatible with spaCy v3.
# We do our own extraction directly with spaCy + regex instead.
import spacy

# Make sure you have run:
#   pip install spacy
#   python -m spacy download en_core_web_sm
try:
    _nlp_model = spacy.load('en_core_web_sm')
except OSError:
    _nlp_model = None
    print("WARNING: spaCy model 'en_core_web_sm' not found. "
          "Run: python -m spacy download en_core_web_sm")

# --- App Setup ---
app = Flask(__name__)
# IMPORTANT: Change this to a random, secret string!
app.config['SECRET_KEY'] = 'your_very_secret_key_change_me_plz'
app.config['UPLOAD_FOLDER'] = 'uploads'
# Configure the SQLite database
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///../instance/site.db'
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
# Initialize the database
db = SQLAlchemy(app)

# --- Admin Credentials ---
ADMIN_USER = {
    "email": "admin@example.com",
    "password": "admin123"
}


# --- Database Models ---
class AnalysisLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    timestamp = db.Column(db.DateTime, index=True, default=datetime.utcnow)
    user_role = db.Column(db.String(50))
    filename = db.Column(db.String(255))
    job_description_snippet = db.Column(db.Text)
    match_score = db.Column(db.Integer)
    matched_skills_json = db.Column(db.Text)  # Storing skills as JSON string
    missing_keywords_json = db.Column(db.Text)  # Storing keywords as JSON string

    def __repr__(self):
        return f'<AnalysisLog {self.filename} - {self.match_score}%>'


# --- Custom Template Filter ---
@app.template_filter('fromjson')
def fromjson_filter(value):
    """Loads a JSON string in the template."""
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return []  # Return empty list on error


# --- Core Logic Functions (from your Streamlit app) ---

def extract_text(uploaded_file):
    """Extracts text from PDF or DOCX file."""
    try:
        if uploaded_file.mimetype == "application/pdf":
            reader = pdf.PdfReader(uploaded_file.stream)
            return "".join([p.extract_text() or "" for p in reader.pages])
        elif uploaded_file.mimetype == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
            return docx2txt.process(uploaded_file.stream)
    except Exception as e:
        print(f"Error extracting text: {e}")
        return ""
    return ""


def analyze_deep_match(resume, jd):
    """Rule-based evaluation using 40+ parameters."""
    resume_lower = resume.lower()
    jd_lower = jd.lower()

    def check(pattern):
        return bool(re.search(pattern, resume_lower))

    checks = {
        "Readability (Flesch > 60)": textstat.flesch_reading_ease(resume) > 60,
        "Keyword Match Count > 15": len(set(jd_lower.split()) & set(resume_lower.split())) > 15,
        "Has Bachelor Degree": check(r"bachelor|b\.sc|b\.e|b\.tech"),
        "Has Master Degree": check(r"master|msc|m\.sc|m\.tech|mba"),
        "Mentions Years of Experience": check(r"\d+\s+years"),
        "Recent Experience (2023, 2024)": "2024" in resume_lower or "2023" in resume_lower,
        "Knows Python": "python" in resume_lower,
        "Knows Java": "java" in resume_lower,
        "Knows SQL": "sql" in resume_lower,
        "Knows AWS": "aws" in resume_lower,
        "Mentions Communication": "communication" in resume_lower,
        "Mentions Leadership": "leadership" in resume_lower,
        "Mentions Teamwork": "team" in resume_lower,
        "Mentions Problem Solving": check(r"problem|solve"),
        "Uses Action Verbs": check(r"\b(managed|led|created|built|improved|designed|implemented)\b"),
        "Uses Numbers/Qty": check(r"\d+[%+]"),
        "LinkedIn Mentioned": "linkedin" in resume_lower,
        "GitHub Mentioned": "github" in resume_lower,
        "Email Present": check(r"[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}"),
        "Phone Number Present": check(r"\b\d{10}\b|\+\d{1.3}\s?\d{10,12}"),
        "Has Summary/Objectives Section": check(r"summary|objective"),
        "Uses Bullet Points": check(r"[\*\-\u2022]"),
    }

    score = sum(1 for passed in checks.values() if passed)
    return score, len(checks), checks


# --- Flask Routes ---

@app.route('/')
def index():
    """Renders the main analysis page with tabs."""
    active_tab = request.args.get('tab', 'seeker')
    return render_template('index.html', active_tab=active_tab, active_page=active_tab, results=None, user_role=None)


@app.route('/analyze', methods=['GET', 'POST'])
def analyze():
    """Handles the form submission for analysis AND re-renders the index page with results."""
    if request.method == 'GET':
        return redirect(url_for('index', tab='recruiter'))
    if 'resumes' not in request.files:
        flash('No file part', 'warning')
        return redirect(url_for('index'))

    job_desc = request.form.get('job_desc', '')
    user_role = request.form.get('user_role', 'Job Seeker')
    gemini_api_key = request.form.get('gemini_api_key', '').strip()
    uploaded_files = request.files.getlist('resumes')
    active_tab = 'seeker' if user_role == 'Job Seeker' else 'recruiter'

    if not gemini_api_key:
        flash('A Gemini API key is required to run the analysis.', 'warning')
        return redirect(url_for('index', tab=active_tab))

    if not job_desc.strip():
        flash('Job Description is required.', 'warning')
        return redirect(url_for('index', tab=active_tab))

    if not uploaded_files or all(f.filename == '' for f in uploaded_files):
        flash('At least one resume file is required.', 'warning')
        return redirect(url_for('index', tab=active_tab))

    results = []
    logs_to_add = []

    for uploaded_file in uploaded_files:
        if uploaded_file and (
                uploaded_file.mimetype == "application/pdf" or
                uploaded_file.mimetype == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        ):
            filename = secure_filename(uploaded_file.filename)
            resume_text = extract_text(uploaded_file)

            if not resume_text:
                flash(f"Could not extract text from {filename}.", "danger")
                continue

            # --- Feature: Readability Score ---
            readability_score = textstat.flesch_reading_ease(resume_text)

            rb_score, total_params, rb_checks = analyze_deep_match(resume_text, job_desc)
            fallback_match_percent = int((rb_score / total_params) * 100)

            prompt = get_prompt(resume_text, job_desc, user_role)
            output = generate_response(prompt, api_key=gemini_api_key)

            if not output:
                # --- UPDATED: Handle None return from generate_response ---
                flash(f"AI analysis failed for {filename}. Error communicating with API.", "danger")
                continue

            try:
                cleaned = output.replace("```json", "").replace("```", "").strip()
                data = json.loads(cleaned)
                final_match_percent = int(
                    data.get("Job Description Match", f"{fallback_match_percent}%").replace('%', ''))

                raw_recs = data.get("Recommendations", "N/A")
                rec_list = re.split(r'\n?\s*\d+\.\s+', raw_recs)
                cleaned_recs = [r.strip().rstrip('.') for r in rec_list if r.strip()]

                matched_skills = data.get("Skill Match Analysis", {}).get("Matched Skills", {})
                missing_keywords = data.get("Missing Keywords", [])

                # Add analysis to results for display
                results.append({
                    "filename": filename,
                    "score": final_match_percent,
                    "rule_check": rb_checks,
                    "readability": round(readability_score, 2),  # Add readability
                    "data": data,
                    "skills": matched_skills,
                    "missing_keywords": missing_keywords,
                    "summary": data.get("Candidate Summary", "N/A"),
                    "recommendations": data.get("Recommendations", "N/A"),
                    "recommendations_list": cleaned_recs
                })

                # --- Create Database Log ---
                job_snippet = (job_desc[:150] + '...') if len(job_desc) > 150 else job_desc
                new_log = AnalysisLog(
                    user_role=user_role,
                    filename=filename,
                    job_description_snippet=job_snippet,
                    match_score=final_match_percent,
                    matched_skills_json=json.dumps(list(matched_skills.keys())),
                    missing_keywords_json=json.dumps(missing_keywords)
                )
                logs_to_add.append(new_log)

            except Exception as e:
                flash(f"Error parsing AI response for {filename}: {e}", "danger")
                print(f"Failed to parse JSON: {e}\nRaw output: {output}")

    # --- Commit all logs to database ---
    if logs_to_add:
        try:
            db.session.add_all(logs_to_add)
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            print(f"Error saving to database: {e}")
            flash("Error saving analysis results to database.", "danger")

    # --- Process results for Recruiter features ---
    common_batch_skills = []
    if user_role == 'Recruiter':
        # Feature: Sort candidates by score
        results.sort(key=lambda x: x['score'], reverse=True)

        # Feature: Batch common skills
        batch_skill_counter = Counter()
        for r in results:
            batch_skill_counter.update(r['skills'].keys())
        common_batch_skills = batch_skill_counter.most_common(5)

        # Feature: Store slim data for CSV download (avoid session cookie overflow)
        session['last_analysis_for_csv'] = [
            {
                'filename': r['filename'],
                'score': r['score'],
                'summary': r.get('summary', '')[:300],
                'skills': r['skills'],
                'missing_keywords': r['missing_keywords'],
            }
            for r in results
        ]

    # --- Re-render the index page with results ---
    return render_template(
        'index.html',
        active_tab=active_tab,
        active_page=active_tab,  # <-- Pass active_page
        results=results,
        user_role=user_role,
        job_desc=job_desc,
        common_batch_skills=common_batch_skills
    )


# ---------------------------------------------------------------------------
# NLP helper functions — pure spaCy v3, no pyresparser
# ---------------------------------------------------------------------------

# A broad but curated tech/professional skills vocabulary used for matching.
# Kept in a frozenset for O(1) lookup.
_KNOWN_SKILLS = frozenset([
    # Programming languages
    "python","java","javascript","typescript","c","c++","c#","ruby","php","swift",
    "kotlin","go","golang","rust","scala","r","matlab","perl","bash","shell",
    "powershell","sql","nosql","html","css","xml","json","yaml",
    # Frameworks / libraries
    "react","angular","vue","django","flask","fastapi","spring","springboot",
    "node","nodejs","express","laravel","rails","tensorflow","pytorch","keras",
    "scikit-learn","sklearn","pandas","numpy","matplotlib","seaborn","opencv",
    "hadoop","spark","kafka","airflow","celery","redis","graphql","rest","soap",
    # Cloud / DevOps
    "aws","azure","gcp","docker","kubernetes","k8s","terraform","ansible",
    "jenkins","gitlab","github","git","ci/cd","devops","linux","unix","nginx",
    "apache","heroku","vercel","netlify",
    # Databases
    "mysql","postgresql","postgres","mongodb","sqlite","oracle","cassandra",
    "dynamodb","firebase","elasticsearch","redis","neo4j","snowflake","bigquery",
    # Data / ML / AI
    "machine learning","deep learning","nlp","natural language processing",
    "computer vision","data science","data analysis","data engineering",
    "statistics","regression","classification","clustering","neural network",
    "llm","generative ai","prompt engineering","tableau","power bi","excel",
    # Soft / general professional
    "communication","leadership","teamwork","problem solving","agile","scrum",
    "jira","confluence","project management","product management",
    # Testing
    "selenium","pytest","junit","jest","cypress","postman","unit testing",
    # Other popular tech
    "blockchain","microservices","api","sdk","iot","embedded","arduino","linux",
])

# Education keyword patterns
_EDU_KEYWORDS = re.compile(
    r'(b\.?tech|b\.?e\.?|b\.?sc|bachelor|m\.?tech|m\.?sc|mba|master|ph\.?d|'
    r'diploma|degree|engineering|computer science|information technology|'
    r'electronics|mechanical|civil|electrical)',
    re.IGNORECASE
)

# Experience section patterns (lines near these headings)
_EXP_KEYWORDS = re.compile(
    r'(experience|work history|employment|internship|project|worked at|'
    r'developer|engineer|analyst|manager|consultant|intern)',
    re.IGNORECASE
)


def _extract_nlp_data(text: str) -> dict:
    """
    Extract name, email, phone, skills, education, experience from
    plain resume text using spaCy NER + regex. No pyresparser needed.
    """
    # --- Email ---
    email_match = re.search(
        r'[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}', text
    )
    email = email_match.group(0) if email_match else None

    # --- Phone ---
    phone_match = re.search(
        r'(\+?\d[\d\s\-().]{8,}\d)', text
    )
    phone = phone_match.group(0).strip() if phone_match else None

    # --- Name via spaCy PERSON entity (first one found, usually at top) ---
    name = None
    if _nlp_model:
        # Only run NER on the first 500 chars — name is almost always there
        doc = _nlp_model(text[:500])
        for ent in doc.ents:
            if ent.label_ == 'PERSON' and len(ent.text.split()) >= 2:
                name = ent.text.strip()
                break

    # --- Skills: match lower-cased resume tokens against _KNOWN_SKILLS ---
    text_lower = text.lower()
    # Multi-word skills first, then single-word
    found_skills = []
    for skill in sorted(_KNOWN_SKILLS, key=lambda s: -len(s)):  # longest first
        if re.search(r'\b' + re.escape(skill) + r'\b', text_lower):
            found_skills.append(skill)

    # --- Education: grab lines containing education keywords ---
    edu_lines = []
    for line in text.splitlines():
        line = line.strip()
        if line and _EDU_KEYWORDS.search(line):
            clean = re.sub(r'\s+', ' ', line)
            if len(clean) > 5 and clean not in edu_lines:
                edu_lines.append(clean)
    edu_lines = edu_lines[:6]  # cap at 6

    # --- Experience: grab lines containing experience/role keywords ---
    exp_lines = []
    for line in text.splitlines():
        line = line.strip()
        if line and _EXP_KEYWORDS.search(line):
            clean = re.sub(r'\s+', ' ', line)
            if len(clean) > 10 and clean not in exp_lines:
                exp_lines.append(clean)
    exp_lines = exp_lines[:8]  # cap at 8

    return {
        'name':      name,
        'email':     email,
        'phone':     phone,
        'skills':    found_skills,
        'education': edu_lines,
        'experience': exp_lines,
    }


# --- Route for NLP Version page ---
@app.route('/nlp-version')
def nlp_version():
    return render_template('nlp_version.html', active_page='nlp_version', results=None)


# --- Route for NLP Analysis ---
@app.route('/analyze_nlp', methods=['POST'])
def analyze_nlp():
    """Handles NLP-based resume analysis using spaCy v3 directly (no pyresparser)."""
    if 'resume' not in request.files:
        flash('No file part', 'warning')
        return redirect(url_for('nlp_version'))

    job_desc = request.form.get('job_desc', '')
    uploaded_file = request.files['resume']

    if not job_desc.strip():
        flash('Job Description is required.', 'warning')
        return redirect(url_for('nlp_version'))

    if not uploaded_file or uploaded_file.filename == '':
        flash('A resume file is required.', 'warning')
        return redirect(url_for('nlp_version'))

    allowed = (
        "application/pdf",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    if not (uploaded_file and uploaded_file.mimetype in allowed):
        flash('Invalid file type. Please upload .pdf or .docx', 'warning')
        return redirect(url_for('nlp_version'))

    filename = secure_filename(uploaded_file.filename)
    resume_path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
    uploaded_file.save(resume_path)

    try:
        # 1. Extract raw text (reuse existing extract_text logic via stream)
        resume_text = ""
        if uploaded_file.mimetype == "application/pdf":
            reader = pdf.PdfReader(resume_path)
            resume_text = "".join([p.extract_text() or "" for p in reader.pages])
        else:
            resume_text = docx2txt.process(resume_path)

        if not resume_text.strip():
            flash("Could not extract text from the resume. The file may be scanned/image-based.", "danger")
            return redirect(url_for('nlp_version'))

        # 2. Run our custom NLP extractor
        parsed = _extract_nlp_data(resume_text)

        # 3. Build JD token set for matching
        jd_lower = job_desc.lower()
        # Include both single words and known multi-word skills present in JD
        jd_skill_hits = set()
        for skill in _KNOWN_SKILLS:
            if re.search(r'\b' + re.escape(skill) + r'\b', jd_lower):
                jd_skill_hits.add(skill)

        resume_skills_set = set(parsed['skills'])

        # 4. Matched / missing
        matched_skills = sorted(resume_skills_set & jd_skill_hits)
        missing_skills = sorted(jd_skill_hits - resume_skills_set)

        # 5. Score = matched / total JD skills required
        if jd_skill_hits:
            score = min(100, int(len(matched_skills) / len(jd_skill_hits) * 100))
        elif resume_skills_set:
            score = 50  # JD has no recognisable skills to compare against
        else:
            score = 0

        results = {
            "name":           parsed['name'],
            "email":          parsed['email'],
            "phone":          parsed['phone'],
            "experience":     parsed['experience'],
            "education":      parsed['education'],
            "all_skills":     sorted(parsed['skills']),
            "matched_skills": matched_skills,
            "missing_skills": missing_skills,
            "score":          score,
            "filename":       filename,
        }

        if os.path.exists(resume_path):
            os.remove(resume_path)

        return render_template('nlp_version.html', active_page='nlp_version', results=results)

    except Exception as e:
        if os.path.exists(resume_path):
            os.remove(resume_path)
        print(f"Error during NLP parsing: {e}")
        flash(f"NLP parsing failed: {e}", "danger")
        return redirect(url_for('nlp_version'))



# --- Company Analysis routes ---
from linkedin_scraper import scrape_company, suggest_companies

@app.route('/company-analysis')
def company_analysis():
    return render_template('company_analysis.html', active_page='company_analysis',
                           results=None)


@app.route('/api/company-suggest')
def company_suggest():
    """JSON endpoint for live autocomplete — called by JS as user types."""
    from flask import jsonify
    query = request.args.get('q', '').strip()
    if len(query) < 2:
        return jsonify([])
    suggestions = suggest_companies(query, limit=8)
    return jsonify(suggestions)


@app.route('/analyze_company', methods=['POST'])
def analyze_company():
    company_name = request.form.get('company_name', '').strip()
    company_slug = request.form.get('company_slug', '').strip()
    if not company_name:
        flash('Please enter a company name.', 'warning')
        return redirect(url_for('company_analysis'))

    lookup_name = company_slug if company_slug else company_name
    results = scrape_company(lookup_name)

    if results and company_slug and not results.get('name'):
        results['name'] = company_name

    return render_template(
        'company_analysis.html',
        active_page='company_analysis',
        results=results,
    )


# --- Route for Create Resume page ---
@app.route('/create-resume')
def create_resume():
    return render_template('create_resume.html', active_page='create_resume')


@app.route('/download_csv')
def download_csv():
    """Generates and downloads a CSV of the last recruiter analysis."""
    # Check if data is in session from a recent analysis
    if 'last_analysis_for_csv' not in session:
        flash('No analysis data found to download. Please run a new batch analysis.', 'warning')
        return redirect(url_for('index', tab='recruiter'))

    data = session.pop('last_analysis_for_csv', [])
    if not data:
        flash('Analysis data was empty.', 'warning')
        return redirect(url_for('index', tab='recruiter'))

    si = io.StringIO()
    cw = csv.writer(si)
    cw.writerow(['Filename', 'Match Score (%)', 'Summary', 'Matched Skills', 'Missing Keywords'])

    for r in data:
        matched = " | ".join(r['skills'].keys())
        missing = " | ".join(r['missing_keywords'])
        cw.writerow([r['filename'], r['score'], r['summary'], matched, missing])

    output = si.getvalue()

    return Response(
        output,
        mimetype="text/csv",
        headers={"Content-disposition": "attachment; filename=resume_analysis_summary.csv"}
    )


@app.route('/login', methods=['GET', 'POST'])
def login():
    """Handles admin login."""
    if request.method == 'POST':
        email = request.form.get('email')
        password = request.form.get('password')

        if email == ADMIN_USER['email'] and password == ADMIN_USER['password']:
            session['is_admin'] = True
            flash('Login successful!', 'success')
            return redirect(url_for('admin_portal'))
        else:
            flash('Invalid credentials. Please try again.', 'danger')
            return redirect(url_for('login'))

    return render_template('login.html', active_page=None)  # <-- Pass active_page


@app.route('/admin')
def admin_portal():
    """Displays the advanced admin portal with tabs."""
    if 'is_admin' not in session or not session['is_admin']:
        return redirect(url_for('login'))

    active_tab = request.args.get('tab', 'dashboard')

    if active_tab == 'logs':
        page = request.args.get('page', 1, type=int)
        logs_pagination = db.session.query(AnalysisLog).order_by(AnalysisLog.timestamp.desc()).paginate(page=page,
                                                                                                        per_page=20)
        return render_template('admin.html', active_tab='logs', active_page='admin',
                               logs_pagination=logs_pagination)  # <-- Pass pagination

    else:
        # Dashboard Logic
        total_analyses = db.session.query(AnalysisLog).count()
        avg_score_query = db.session.query(db.func.avg(AnalysisLog.match_score)).scalar()
        avg_score = round(avg_score_query, 1) if avg_score_query else 0

        role_counts_query = db.session.query(AnalysisLog.user_role, db.func.count(AnalysisLog.user_role)).group_by(
            AnalysisLog.user_role).all()
        role_counts = dict(role_counts_query)
        recruiter_count = role_counts.get('Recruiter', 0)
        seeker_count = role_counts.get('Job Seeker', 0)

        all_skills_json = db.session.query(AnalysisLog.matched_skills_json).all()
        skill_counter = Counter()
        for skills_json in all_skills_json:
            try:
                skills_list = json.loads(skills_json[0])
                if isinstance(skills_list, list):
                    skill_counter.update(skills_list)
            except:
                continue
        common_skills = skill_counter.most_common(10)

        recent_logs = db.session.query(AnalysisLog).order_by(AnalysisLog.timestamp.desc()).limit(5).all()

        stats = {
            "total_analyses": total_analyses,
            "avg_score": avg_score,
            "recruiter_count": recruiter_count,
            "seeker_count": seeker_count
        }

        return render_template('admin.html', active_tab='dashboard', stats=stats, common_skills=common_skills,
                               recent_logs=recent_logs, active_page='admin')  # <-- Pass active_page


@app.route('/logout')
def logout():
    """Logs the admin out."""
    session.pop('is_admin', None)
    flash('You have been logged out.', 'success')
    return redirect(url_for('index'))


# --- Create Database Tables ---
with app.app_context():
    db.create_all()

# --- Run the App ---
if __name__ == '__main__':
    app.run(debug=True)