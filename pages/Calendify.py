import streamlit as st
import pandas as pd
import gspread
import holidays
from google.oauth2 import service_account
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from icalendar import Calendar, Event
import uuid
import re

st.sidebar.page_link("Meetable.py", label="Meetable")
st.sidebar.page_link("pages/Calendify.py", label="***NEW*** Calendify")
st.sidebar.page_link("pages/Lesson Swap Generator.py", label="***NEW*** Lesson Swap Generator")

# ============================================================
# STREAMLIT USER INTERFACE
# ============================================================

st.title("📅 Calendify My Timetable!")

st.write(
    "Generate a calendar file from your teaching timetable "
    "for import into Google Calendar."
)

st.markdown("This app is currently available for: :red[**Term 1 2027**] (Ver2.7, 30 December 2026)")

st.markdown(":blue[**Disclaimer:**]") 
st.markdown("* :blue[The database of Public Holidays are sourced from the Ministry of Manpower's website, but may not be updated regularly. School Holidays (such as Youth Day, Teachers' Day and  off-in-lieu for holidays falling on Saturdays) are NOT included. Please cross-check with a calendar for better accuracy.]")

# ============================================================
# CONFIGURATION
# CHANGE THESE WHEN CHANGING TERMS
# ============================================================

teachertt = "2027T1TeacherTT"

WEEK_1_MONDAY = date(2027, 1, 4)
REPEAT_COUNT = 5

TIMEZONE = ZoneInfo("Asia/Singapore")

DAY_OFFSETS = {
    "Monday": 0,
    "Tuesday": 1,
    "Wednesday": 2,
    "Thursday": 3,
