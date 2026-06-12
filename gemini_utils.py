import google.generativeai as genai
import json
import re

gen_config = {"temperature": 0.4, "top_p": 1, "top_k": 32, "max_output_tokens": 2048}
safety_config = [
    {"category": f"HARM_CATEGORY_{cat}", "threshold": "BLOCK_MEDIUM_AND_ABOVE"}
    for cat in ["HARASSMENT", "HATE_SPEECH", "SEXUALLY_EXPLICIT", "DANGEROUS_CONTENT"]
]


def get_prompt(resume, jd, role):
    """Builds the prompt for the Gemini API."""
    base_prompt = f"""
    Resume:
    {resume}

    Job Description:
    {jd}
    """
    if role == "Recruiter":
        instruction = """
        You are an ATS assistant helping HR professionals.
        Analyze the resume against the job description and return this JSON:
        {
          "Job Description Match": "XX%",
          "Missing Keywords": ["..."],
          "Candidate Summary": "...",
          "Experience": "...",
          "Skill Match Analysis": {
            "Matched Skills": {"...": 8},
            "Unmatched Skills": ["..."]
          },
          "Recommendations": "..."
        }
        """
    else:  # Job Seeker
        instruction = """
        You are a career coach analyzing this resume for improvement.
        Return the following JSON:
        {
          "Job Description Match": "XX%",
          "Missing Keywords": ["..."],
          "Candidate Summary": "...",
          "Experience": "...",
          "Skill Match Analysis": {
            "Matched Skills": {"...": 8},
            "Unmatched Skills": ["..."]
          },
          "Recommendations": "..."
        }
        """
    return instruction + base_prompt


def generate_response(prompt, api_key=None):
    """
    Gets AI-generated JSON using Gemini.
    api_key: user-supplied key (preferred). Falls back to 'Gemini_API' file.
    Returns the response text on success, or None on failure.
    """
    # Resolve which key to use
    key_to_use = None
    if api_key and api_key.strip():
        key_to_use = api_key.strip()
    else:
        try:
            with open("Gemini_API", "r") as f:
                key_to_use = f.read().strip()
        except FileNotFoundError:
            print("WARNING: No API key provided and 'Gemini_API' file not found.")
            return None

    if not key_to_use:
        print("ERROR: Empty API key.")
        return None

    try:
        genai.configure(api_key=key_to_use)
        model = genai.GenerativeModel(
            model_name="gemini-2.5-flash-lite",
            generation_config=gen_config,
            safety_settings=safety_config,
        )
        return model.generate_content(prompt).text
    except Exception as e:
        print(f"Error calling Gemini API: {e}")
        return None