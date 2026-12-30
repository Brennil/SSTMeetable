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
    "Friday": 4
}

TERM_END = WEEK_1_MONDAY + timedelta(
    weeks=REPEAT_COUNT * 2 - 1,
    days=4
)

st.set_page_config(
    page_title="Calendify My Timetable!",
    page_icon="📅",
    layout = "wide"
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
    teacher_list = worksheet.col_values(1)[1:]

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
# RETRIEVE SINGAPORE PUBLIC HOLIDAYS
# ============================================================

@st.cache_data
def get_public_holidays(start_date, end_date):

    # Support terms spanning multiple calendar years
    sg_holidays = holidays.Singapore(
        years=range(
            start_date.year,
            end_date.year + 1
        ),
        observed=True
    )

    # Retain only holidays within the term
    term_holidays = {
        holiday_date: holiday_name
        for holiday_date, holiday_name
        in sg_holidays.items()
        if start_date <= holiday_date <= end_date
    }

    return dict(sorted(term_holidays.items()))


# ============================================================
# GENERATE EVENT TITLE
# ============================================================

def get_event_title(
    classes,
    subject,
    teacher_name,
    title_format,
    custom_format=""
):

    # If there is no class, use the subject only
    if not classes:
        return subject

    if title_format == "Class - Subject":

        return f"{classes} - {subject}"

    elif title_format == "Subject - Class":

        return f"{subject} - {classes}"

    elif title_format == "Subject only":

        return subject

    elif title_format == "Class only":

        return classes

    elif title_format == "Custom format":

        title = custom_format.replace(
            "{class}", classes
        ).replace(
            "{subject}", subject
        ).replace(
            "{teacher}", teacher_name
        )

        return title.strip() or subject

    return f"{classes} - {subject}"


# ============================================================
# GENERATE CALENDAR FILE
# ============================================================

def generate_calendar(
    teacher_name,
    timetable,
    title_format,
    custom_format,
    skip_public_holidays,
    public_holidays
):

    cal = Calendar()

    cal.add(
        "prodid",
        "-//Timetable to Calendar//EN"
    )

    cal.add("version", "2.0")
    cal.add("calscale", "GREGORIAN")
    cal.add("X-WR-CALNAME", f"{teacher_name} Timetable")
    cal.add("X-WR-TIMEZONE", "Asia/Singapore")

    preview = []
    skipped = []
    excluded_holidays = []

    # ========================================================
    # PROCESS EACH TIMETABLE ROW
    # ========================================================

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

            # Class is optional
            classes = (
                ""
                if pd.isna(lesson["Class(es)"])
                else str(lesson["Class(es)"]).strip()
            )

            # Subject is compulsory
            subject = (
                ""
                if pd.isna(lesson["Subject"])
                else str(lesson["Subject"]).strip()
            )

            if not subject:
                raise ValueError("Missing subject")

            # Generate customised event title
            title = get_event_title(
                classes,
                subject,
                teacher_name,
                title_format,
                custom_format
            )

            # =================================================
            # CHECK EACH OCCURRENCE FOR PUBLIC HOLIDAYS
            # =================================================

            actual_occurrences = []
            excluded_dates = []

            for occurrence in range(REPEAT_COUNT):

                occurrence_date = lesson_date + timedelta(
                    weeks=2 * occurrence
                )

                if (
                    skip_public_holidays
                    and occurrence_date in public_holidays
                ):

                    excluded_dates.append(
                        occurrence_date
                    )

                    excluded_holidays.append({
                        "Date": occurrence_date,

                        "Day": occurrence_date.strftime(
                            "%A"
                        ),

                        "Public Holiday": public_holidays[
                            occurrence_date
                        ],

                        "Start Time": start_time.strftime(
                            "%H:%M"
                        ),

                        "End Time": end_time.strftime(
                            "%H:%M"
                        ),

                        "Event Title": title
                    })

                else:

                    actual_occurrences.append(
                        occurrence_date
                    )

            # Do not create an event if all occurrences
            # fall on public holidays
            if not actual_occurrences:
                continue

            # =================================================
            # CREATE CALENDAR EVENT
            # =================================================

            # Start the series on the first valid occurrence.
            # This avoids having DTSTART itself excluded.
            first_occurrence = actual_occurrences[0]
            last_occurrence = actual_occurrences[-1]

            start_datetime = datetime.combine(
                first_occurrence,
                start_time,
                tzinfo=TIMEZONE
            )

            end_datetime = datetime.combine(
                first_occurrence,
                end_time,
                tzinfo=TIMEZONE
            )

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
            # Independent of the selected title format
            event_id = (
                f"{teachertt}|{teacher_name}|"
                f"{lesson_date}|{start_time}|{end_time}|"
                f"{classes}|{subject}"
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

            # =================================================
            # SET RECURRENCE RULE
            # =================================================

            # Number of fortnightly slots between the first
            # and last valid occurrences, including both.
            recurrence_count = (
                (last_occurrence - first_occurrence).days
                // 14
            ) + 1

            if recurrence_count > 1:

                event.add("rrule", {
                    "freq": "weekly",
                    "interval": 2,
                    "count": recurrence_count
                })

            # =================================================
            # EXCLUDE PUBLIC HOLIDAY OCCURRENCES
            # =================================================

            # EXDATE removes individual occurrences
            # within the recurring series.
            for excluded_date in excluded_dates:

                if (
                    first_occurrence
                    <= excluded_date
                    <= last_occurrence
                ):

                    excluded_datetime = datetime.combine(
                        excluded_date,
                        start_time,
                        tzinfo=TIMEZONE
                    )

                    event.add(
                        "exdate",
                        excluded_datetime.astimezone(
                            timezone.utc
                        )
                    )

            cal.add_component(event)

            # =================================================
            # ADD LESSON TO PREVIEW
            # =================================================

            preview.append({

                "Week": str(
                    lesson["Week"]
                ).strip().capitalize(),

                "Day": lesson_date.strftime("%A"),

                "First Lesson": first_occurrence.strftime(
                    "%d %b %Y"
                ),

                "Start Time": start_time.strftime("%H:%M"),

                "End Time": end_time.strftime("%H:%M"),

                "Event Title": title,

                "Last Lesson": last_occurrence.strftime(
                    "%d %b %Y"
                ),

                "Occurrences": len(actual_occurrences),

                "Excluded": len(excluded_dates)

            })

        except (ValueError, TypeError, OverflowError) as e:

            skipped.append(
                f"Worksheet Row {index + 4}: {e}"
            )

    # ========================================================
    # PREPARE TIMETABLE PREVIEW
    # ========================================================

    preview_df = pd.DataFrame(preview)

    if not preview_df.empty:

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

    # ========================================================
    # PREPARE EXCLUDED EVENTS DATAFRAME
    # ========================================================

    excluded_df = pd.DataFrame(excluded_holidays)

    if not excluded_df.empty:

        excluded_df = (
            excluded_df
            .sort_values(["Date", "Start Time"])
            .reset_index(drop=True)
        )

        excluded_df["Date"] = pd.to_datetime(
            excluded_df["Date"]
        ).dt.strftime("%d %b %Y")

    return (
        cal.to_ical(),
        preview_df,
        skipped,
        excluded_df
    )

# ============================================================
# VALIDATE CONFIGURATION
# ============================================================

if WEEK_1_MONDAY.weekday() != 0:

    st.error(
        "The start date of Week 1 must be a Monday."
    )

    st.stop()

if REPEAT_COUNT < 1:

    st.error(
        "The number of repetitions must be at least 1."
    )

    st.stop()


# ============================================================
# DISPLAY TERM INFORMATION
# ============================================================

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
# CALENDAR CUSTOMISATION
# ============================================================

st.subheader("Calendar Customisation")

title_format = st.selectbox(
    "Event Title Format",
    options=[
        "Class - Subject",
        "Subject - Class",
        "Subject only",
        "Class only",
        "Custom format"
    ]
)

custom_format = ""

if title_format == "Custom format":

    custom_format = st.text_input(
        "Enter your preferred event title format",
        value="{class} - {subject}",
        help=(
            "Use {class}, {subject} and {teacher} "
            "as placeholders."
        )
    )

# Generate an example of the selected format
example_title = get_event_title(
    "S3-01",
    "Computing+",
    teacher_name,
    title_format,
    custom_format
)

st.caption(f"Example event title: {example_title}")

st.caption(
    "Events without an associated class will use "
    "the subject as the event title."
)


# ============================================================
# PUBLIC HOLIDAY TOGGLE
# ============================================================

skip_public_holidays = st.toggle(
    "Skip Singapore Public Holidays",
    value=True,
    help=(
        "Exclude events that fall on Singapore national "
        "public holidays, including observed holidays. "
        "MOE scheduled school holidays are not excluded."
    )
)


# ============================================================
# MORNING ASSEMBLY TOGGLE
# ============================================================

skip_morning_assembly = st.toggle(
    "Skip Morning Assembly",
    value=False,
    help='Exclude all events with the subject "Morning Assem".'
)

if skip_morning_assembly:

    morning_assembly_mask = (
        timetable["Subject"]
        .fillna("")
        .astype(str)
        .str.strip()
        .str.casefold()
        .eq("morning assem")
    )

    excluded_assembly_count = int(morning_assembly_mask.sum())

    timetable = timetable.loc[~morning_assembly_mask].copy()

    st.caption(
        f"Morning Assembly: {excluded_assembly_count} "
        "fortnightly timetable entries excluded."
    )


# ============================================================
# RETRIEVE PUBLIC HOLIDAYS FOR THE TERM
# ============================================================

public_holidays = {}

if skip_public_holidays:

    try:

        public_holidays = get_public_holidays(
            WEEK_1_MONDAY,
            TERM_END
        )

    except Exception as e:

        st.error(
            f"Unable to retrieve public holidays: {e}"
        )

        st.stop()


# ============================================================
# DISPLAY PUBLIC HOLIDAYS DURING THE TERM
# ============================================================

if skip_public_holidays:

    # Only Monday to Friday holidays can affect lessons
    weekday_holidays = {
        holiday_date: holiday_name
        for holiday_date, holiday_name
        in public_holidays.items()
        if holiday_date.weekday() < 5
    }

    if weekday_holidays:

        st.markdown(
            "#### Public Holidays During the Term"
        )

        holiday_preview = pd.DataFrame([

            {
                "Date": holiday_date.strftime(
                    "%d %b %Y"
                ),

                "Day": holiday_date.strftime("%A"),

                "Public Holiday": holiday_name
            }

            for holiday_date, holiday_name
            in weekday_holidays.items()

        ])

        st.dataframe(
            holiday_preview,
            hide_index=True,
            use_container_width=True
        )

        st.caption(
            "Scheduled events falling on the dates above "
            "will be excluded from your calendar."
        )

    else:

        st.info(
            "There are no weekday public holidays "
            "within the configured term."
        )

else:

    st.caption(
        "Public holiday exclusion is disabled. "
        "No events will be excluded on the basis of public holidays."
    )


# ============================================================
# GENERATE CALENDAR
# ============================================================

ics_data, preview, skipped, excluded_holidays = (
    generate_calendar(
        teacher_name,
        timetable,
        title_format,
        custom_format,
        skip_public_holidays,
        public_holidays
    )
)


# ============================================================
# DISPLAY SKIPPED INVALID ROWS
# ============================================================

if skipped:

    with st.expander(
        f"⚠️ {len(skipped)} invalid row(s) skipped"
    ):

        for message in skipped:
            st.write(message)


# ============================================================
# DISPLAY TIMETABLE PREVIEW
# ============================================================

st.divider()

st.subheader(f"Timetable Preview: {teacher_name}")

st.write("Please double check the lessons listed with your actual timetable.")

if not preview.empty:

    st.dataframe(
        preview,
        hide_index=True,
        use_container_width=True
    )

else:

    st.warning("No valid events available for export.")


# ============================================================
# DISPLAY EVENTS EXCLUDED DUE TO PUBLIC HOLIDAYS
# ============================================================

if skip_public_holidays:

    if not excluded_holidays.empty:

        with st.expander(
            f"View {len(excluded_holidays)} events "
            "excluded due to public holidays",
            expanded=True
        ):

            st.write(
                "The following events will not be "
                "included in your calendar."
            )

            st.dataframe(
                excluded_holidays,
                hide_index=True,
                use_container_width=True
            )

            st.caption(
                "Excluded events will not be rescheduled "
                "or carried forward to subsequent weeks."
            )

    else:

        st.caption(
            "No scheduled events fall on public holidays."
        )


# ============================================================
# DOWNLOAD CALENDAR FILE
# ============================================================

if not preview.empty:

    safe_name = re.sub(
        r"[^\w-]+",
        "_",
        teacher_name
    ).strip("_")

    st.download_button(
        label="📥 Download Calendar File",
        data=ics_data,
        file_name=(
            f"{safe_name}_Timetable_"
            f"{WEEK_1_MONDAY.strftime('%Y%m%d')}.ics"
        ),
        mime="text/calendar",
        type="primary"
    )


# ============================================================
# DISCLAIMER
# ============================================================

if skip_public_holidays:

    st.caption(
        "Events recur every two weeks, excluding Singapore "
        "national public holidays. MOE scheduled school "
        "holidays and school-specific non-teaching days "
        "are not automatically excluded."
    )

else:

    st.caption(
        "Events recur every two weeks without "
        "holiday exclusions."
    )


# ============================================================
# GOOGLE CALENDAR IMPORT INSTRUCTIONS
# ============================================================

with st.expander("How to import into Google Calendar"):

    st.markdown("""
    ### Step 1: Create a new calendar (recommended)

    1. Open [Google Calendar](https://calendar.google.com)
       on your computer.
    2. Click the gear icon and select **Settings**.
    3. Under **Add calendar**, select
       **Create new calendar**.
    4. Give your calendar a name, e.g.
       **2027 Term 1 Timetable**.
    5. Click **Create calendar**.

    ### Step 2: Import your timetable

    1. Download your calendar file using the
       download button above.
    2. In Google Calendar, go to **Settings**.
    3. Select **Import & export**.
    4. Click **Select file from your computer**.
    5. Select the downloaded `.ics` file.
    6. Under **Add to calendar**, select the
       calendar you have just created.
    7. Click **Import**.

    ### Step 3: Verify your timetable

    1. Return to your Google Calendar.
    2. Navigate to the first week of the term.
    3. Check that your lessons appear at the correct
       dates and times.
    4. If you have enabled public holiday exclusions,
       verify that the affected lessons are not present.

    ### Important Notes

    - Creating a separate calendar allows you to
      easily hide, remove or replace your timetable
      when there are changes.
    - Importing the same calendar file multiple times
      may result in duplicate events.
    - To remove an individual lesson, select the event
      and delete **This event** instead of all events
      in the recurring series.
    - Teachers' Day, Youth Day and other MOE scheduled
      school holidays are not automatically excluded.
    """)
