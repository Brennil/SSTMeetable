
import streamlit as st
import pandas as pd
import gspread
from google.oauth2 import service_account
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from icalendar import Calendar, Event
import uuid
import re


# ============================================================
# CONFIGURATION
# CHANGE THESE WHEN CHANGING TERMS
# ============================================================

teachertt = "2026T3TeacherTT"

WEEK_1_MONDAY = date(2027, 1, 4)
REPEAT_COUNT = 5

TIMEZONE = ZoneInfo("Asia/Singapore")

DAY_OFFSETS = {
    "Monday": 0,
    "Tuesday": 1,
    "Wednesday": 2,
    "Thursday": 3,
    "Friday": 4
}

st.set_page_config(
    page_title="Google Calendify My Timetable!",
    page_icon="📅",
    layout="wide"
)


# ============================================================
# GOOGLE SHEETS AUTHENTICATION
# ============================================================

@st.cache_resource
def connect_google_sheets():

    scope = [
        'https://spreadsheets.google.com/feeds',
        'https://www.googleapis.com/auth/drive',
        'https://www.googleapis.com/auth/spreadsheets'
    ]

    credentials = (
        service_account.Credentials.from_service_account_info(
            st.secrets["gcp_service_account"],
            scopes=scope
        )
    )

    return gspread.authorize(credentials)


gc = connect_google_sheets()


# ============================================================
# LOAD TEACHER LIST
# ============================================================

@st.cache_data(ttl=3600)
def load_teachers():

    teachers = gc.open("TeacherList")
    worksheet = teachers.worksheet("Sheet1")

    # Retrieve teacher names from Column A
    # Exclude the header in Row 1
    teacher_list = worksheet.col_values(1)

    # Remove empty entries and duplicate names
    teacher_list = sorted(set(
        name.strip()
        for name in teacher_list
        if name.strip()
    ))

    return teacher_list


# ============================================================
# LOAD SELECTED TEACHER'S TIMETABLE
# ============================================================

@st.cache_data(ttl=3600)
def load_timetable(database, teacher_name):

    workbook = gc.open(database)
    worksheet = workbook.worksheet(teacher_name)

    # Retrieve all values in one API call
    rows = worksheet.get_all_values()

    if len(rows) < 4:
        raise ValueError("No timetable data found.")

    # Headers are on Row 3
    headers = [header.strip() for header in rows[2]]

    # Timetable data starts from Row 4
    df = pd.DataFrame(
        rows[3:],
        columns=headers
    )

    required_columns = [
        "Week",
        "Day",
        "Start Time",
        "End Time",
        "Class(es)",
        "Subject"
    ]

    # Check that all required columns exist
    missing_columns = [
        column for column in required_columns
        if column not in df.columns
    ]

    if missing_columns:
        raise ValueError(
            f"Missing columns: {', '.join(missing_columns)}"
        )

    # Retain only relevant columns
    df = df[required_columns].copy()

    # Remove completely empty rows
    df = df.replace(r"^\s*$", pd.NA, regex=True)
    df = df.dropna(how="all")

    return df


# ============================================================
# CONVERT GOOGLE SHEETS TIME TO PYTHON TIME
# ============================================================

def to_time(value):

    if pd.isna(value):
        raise ValueError("Missing lesson time")

    return time.fromisoformat(str(value).strip())


# ============================================================
# CALCULATE FIRST LESSON DATE
# ============================================================

def get_lesson_date(week, day):

    week = str(week).strip().lower()
    day = str(day).strip().capitalize()

    if week not in ["odd", "even"]:
        raise ValueError(f"Invalid week: {week}")

    if day not in DAY_OFFSETS:
        raise ValueError(f"Invalid day: {day}")

    # Odd Week starts in Week 1
    # Even Week starts in Week 2
    week_offset = 0 if week == "odd" else 7

    day_offset = DAY_OFFSETS[day]

    return WEEK_1_MONDAY + timedelta(
        days=week_offset + day_offset
    )


# ============================================================
# GENERATE CALENDAR FILE
# ============================================================

def generate_calendar(teacher_name, timetable):

    cal = Calendar()

    cal.add(
        "prodid",
        "-//SST Timetable to Calendar//EN"
    )

    cal.add("version", "2.0")
    cal.add("calscale", "GREGORIAN")
    cal.add("X-WR-CALNAME", f"{teacher_name} Timetable")
    cal.add("X-WR-TIMEZONE", "Asia/Singapore")

    preview = []
    skipped = []

    for index, lesson in timetable.iterrows():

        try:

            # Calculate date of first occurrence
            lesson_date = get_lesson_date(
                lesson["Week"],
                lesson["Day"]
            )

            # Retrieve lesson start and end times
            start_time = to_time(lesson["Start Time"])
            end_time = to_time(lesson["End Time"])

            if end_time <= start_time:
                raise ValueError(
                    "End time must be after start time"
                )

            
            # Retrieve class and subject
            classes = (
                ""
                if pd.isna(lesson["Class(es)"])
                else str(lesson["Class(es)"]).strip()
            )
            
            subject = (
                ""
                if pd.isna(lesson["Subject"])
                else str(lesson["Subject"]).strip()
            )
            
            # Subject is compulsory, but class is optional
            if not subject:
                raise ValueError("Missing subject")
            
            # Calendar event title
            if classes:
                title = f"{classes} - {subject}"
            else:
                title = subject


            # Combine date and time
            start_datetime = datetime.combine(
                lesson_date,
                start_time,
                tzinfo=TIMEZONE
            )

            end_datetime = datetime.combine(
                lesson_date,
                end_time,
                tzinfo=TIMEZONE
            )

            # Create calendar event
            event = Event()

            event.add("summary", title)

            event.add(
                "dtstart",
                start_datetime.astimezone(timezone.utc)
            )

            event.add(
                "dtend",
                end_datetime.astimezone(timezone.utc)
            )

            event.add(
                "dtstamp",
                datetime.now(timezone.utc)
            )

            # Generate a consistent unique event ID
            event_id = (
                f"{teachertt}|{teacher_name}|"
                f"{lesson_date}|{start_time}|{end_time}|"
                f"{title}"
            )

            event.add(
                "uid",
                f"{uuid.uuid5(uuid.NAMESPACE_URL, event_id)}"
                "@sst-timetable"
            )

            # Event description
            event.add(
                "description",
                f"Teacher: {teacher_name}\n"
                f"Week: {lesson['Week']}\n"
                f"Class(es): {classes}\n"
                f"Subject: {subject}"
            )

            # Repeat every two weeks, five occurrences
            event.add("rrule", {
                "freq": "weekly",
                "interval": 2,
                "count": REPEAT_COUNT
            })

            cal.add_component(event)

            # Calculate the final occurrence
            last_lesson_date = lesson_date + timedelta(
                weeks=2 * (REPEAT_COUNT - 1)
            )

            # Add lesson to preview
            preview.append({
                "Week": str(
                    lesson["Week"]
                ).strip().capitalize(),

                "Day": lesson_date.strftime("%A"),

                "First Lesson": lesson_date.strftime(
                    "%d %b %Y"
                ),

                "Start Time": start_time.strftime("%H:%M"),

                "End Time": end_time.strftime("%H:%M"),

                "Event Title": title,

                "Last Lesson": last_lesson_date.strftime(
                    "%d %b %Y"
                )
            })

        except (ValueError, TypeError, OverflowError) as e:

            skipped.append(
                f"Worksheet Row {index + 4}: {e}"
            )

    # Create preview dataframe
    preview_df = pd.DataFrame(preview)

    if not preview_df.empty:

        # Sort lessons chronologically
        preview_df["_date"] = pd.to_datetime(
            preview_df["First Lesson"],
            format="%d %b %Y"
        )

        preview_df = (
            preview_df
            .sort_values(["_date", "Start Time"])
            .drop(columns="_date")
            .reset_index(drop=True)
        )

    return cal.to_ical(), preview_df, skipped


# ============================================================
# STREAMLIT USER INTERFACE
# ============================================================

st.title("📅 Timetable to Calendar")

st.write(
    "Generate a calendar file from your teaching timetable "
    "for import into Google Calendar."
)

# Check that Week 1 starts on a Monday
if WEEK_1_MONDAY.weekday() != 0:

    st.error(
        "The start date of Week 1 must be a Monday."
    )

    st.stop()


# Calculate the last Friday of the term
TERM_END = WEEK_1_MONDAY + timedelta(
    weeks=REPEAT_COUNT * 2 - 1,
    days=4
)

st.info(
    f"**Start of Week 1:** "
    f"{WEEK_1_MONDAY.strftime('%d %B %Y')}\n\n"

    f"**End of Week {REPEAT_COUNT * 2}:** "
    f"{TERM_END.strftime('%d %B %Y')}\n\n"

    f"**Duration:** {REPEAT_COUNT * 2} weeks\n\n"

    f"**Time zone:** Singapore (GMT+8)"
)


# ============================================================
# TEACHER SELECTION
# ============================================================

try:

    teacher_list = load_teachers()

except Exception as e:

    st.error(f"Unable to retrieve teacher list: {e}")
    st.stop()


if not teacher_list:

    st.error("No teachers found in TeacherList.")
    st.stop()


teacher_name = st.selectbox(
    "Select Teacher",
    options=teacher_list,
    index=None,
    placeholder="Select your name"
)

if teacher_name is None:
    st.stop()


# ============================================================
# RETRIEVE SELECTED TEACHER'S TIMETABLE
# ============================================================

try:

    with st.spinner("Retrieving your timetable..."):

        timetable = load_timetable(
            teachertt,
            teacher_name
        )

except gspread.exceptions.WorksheetNotFound:

    st.error(
        f"No timetable worksheet found for {teacher_name}."
    )

    st.stop()

except Exception as e:

    st.error(f"Unable to retrieve timetable: {e}")
    st.stop()


# ============================================================
# GENERATE CALENDAR
# ============================================================

ics_data, preview, skipped = generate_calendar(
    teacher_name,
    timetable
)


# Display any skipped rows
if skipped:

    with st.expander(
        f"⚠️ {len(skipped)} row(s) skipped"
    ):

        for message in skipped:
            st.write(message)


if preview.empty:

    st.warning("No valid lessons found.")
    st.stop()


# ============================================================
# DISPLAY TIMETABLE PREVIEW
# ============================================================

st.subheader(f"Timetable Preview: {teacher_name}")

col1, col2, col3 = st.columns(3)

col1.metric(
    "Lessons per 2 Weeks",
    len(preview)
)

col2.metric(
    "Total Calendar Lessons",
    len(preview) * REPEAT_COUNT
)

col3.metric(
    "Number of Weeks",
    REPEAT_COUNT * 2
)

st.dataframe(
    preview,
    hide_index=True,
    use_container_width=True
)


# ============================================================
# DOWNLOAD CALENDAR FILE
# ============================================================

safe_name = re.sub(
    r"[^\w-]+",
    "_",
    teacher_name
).strip("_")

st.download_button(
    label="📥 Download Calendar File",
    data=ics_data,
    file_name=f"{safe_name}_Timetable.ics",
    mime="text/calendar",
    type="primary"
)

st.caption(
    "Lessons recur every two weeks. "
    "Public holidays, school holidays and school events "
    "are not automatically excluded."
)


# ============================================================
# GOOGLE CALENDAR IMPORT INSTRUCTIONS
# ============================================================

with st.expander("How to import into Google Calendar"):

    st.markdown("""
    1. Download your calendar file using the button above.
    2. Open [Google Calendar](https://calendar.google.com)
       on your computer.
    3. Click the gear icon and select **Settings**.
    4. Select **Import & export**.
    5. Select the downloaded `.ics` file.
    6. Choose the calendar to import your lessons into.
    7. Click **Import**.

    **Recommendation:** Create a separate calendar for
    your teaching timetable so that you can easily hide,
    remove or replace it when the timetable changes.
    """)
