import datetime as dt

import gspread
import pandas as pd
import streamlit as st
from google.oauth2 import service_account


# Update these settings when the timetable changes.
TIMETABLE_NAME = "2027T1TeacherTT"
TEACHER_LIST_NAME = "TeacherList"
TEACHER_LIST_TAB = "Sheet1"
CACHE_TTL = 3600

DAY_ORDER = [
    f"{week} {weekday}"
    for week in ("Odd", "Even")
    for weekday in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")
]
DAY_NAMES = {day.casefold(): day for day in DAY_ORDER}
REQUIRED_COLUMNS = [
    "Week", "Day", "Start Time", "End Time", "Periods",
    "Class(es)", "Subject", "Co-teacher(s)"
]


# Timetable helpers

def normalise(value):
    return " ".join(str(value).split()).casefold() if not pd.isna(value) else ""


def to_time(value):
    """Convert a formatted Sheets value to a Python time."""
    if pd.isna(value) or not str(value).strip():
        return None
    if isinstance(value, dt.time):
        return value
    if isinstance(value, dt.datetime):
        return value.time()
    return pd.to_datetime(str(value).strip()).time()


def split_classes(value):
    """Support comma, slash and semicolon separated classes."""
    if pd.isna(value):
        return set()
    text = str(value).replace("/", ",").replace(";", ",")
    return {item.strip().upper() for item in text.split(",") if item.strip()}


def get_teacher_classes(df):
    return set().union(*(split_classes(value) for value in df["Class(es)"]))


def times_overlap(start1, end1, start2, end2):
    # Adjacent lessons do not overlap.
    return start1 < end2 and start2 < end1


def teacher_is_free(timetable, teacher, day, start, end):
    """Check availability over the exact interval on the combined Day."""
    if teacher not in timetable or start is None or end is None or start >= end:
        return False

    df = timetable[teacher]
    lessons = df[df["Day"] == day]

    return not any(
        times_overlap(start, end, row["Start Time"], row["End Time"])
        for _, row in lessons.iterrows()
    )


# Google Sheets data loading

def parse_teacher_sheet(values):
    """Convert rows starting at A3 into one teacher's timetable."""
    if not values:
        return None

    headers = [str(value).strip() for value in values[0]]
    if len(set(headers)) != len(headers) or not set(REQUIRED_COLUMNS).issubset(headers):
        return None

    rows = [
        (list(row) + [""] * len(headers))[:len(headers)]
        for row in values[1:]
        if any(str(value).strip() for value in row)
    ]
    if not rows:
        raise ValueError("No timetable entries found.")

    df = pd.DataFrame(rows, columns=headers)
    df = df[REQUIRED_COLUMNS].copy()

    # Combine Week and Day once; all other functions use the combined Day.
    df["Day"] = (
        df["Week"].astype(str).str.strip() + " "
        + df["Day"].astype(str).str.strip()
    ).map(lambda day: DAY_NAMES.get(normalise(day)))
    df.drop(columns="Week", inplace=True)

    df["Start Time"] = df["Start Time"].map(to_time)
    df["End Time"] = df["End Time"].map(to_time)
    df["Periods"] = pd.to_numeric(df["Periods"], errors="coerce")

    # Do not silently mark a teacher free if their timetable is incomplete.
    invalid = df["Day"].isna() | df["Start Time"].isna() | df["End Time"].isna()
    if invalid.any() or any(
        start >= end for start, end in zip(df["Start Time"], df["End Time"])
        if start is not None and end is not None
    ):
        raise ValueError("Invalid day, start time or end time in timetable.")

    return df.reset_index(drop=True)


@st.cache_data(ttl=CACHE_TTL)
def load_data(spreadsheet_name, teacher_list_name, teacher_list_tab):
    """Load roster-matched timetables using teacher names from cell A1."""
    credentials = service_account.Credentials.from_service_account_info(
        st.secrets["gcp_service_account"],
        scopes=[
            "https://www.googleapis.com/auth/spreadsheets.readonly",
            "https://www.googleapis.com/auth/drive.readonly",
        ],
    )
    gc = gspread.authorize(credentials)

    # TeacherList is the authoritative roster and department mapping.
    roster = gc.open(teacher_list_name).worksheet(teacher_list_tab).get("A:B")
    departments = {}
    roster_names = {}
    for row in roster:
        if not row or not normalise(row[0]):
            continue
        name = str(row[0]).strip()
        if normalise(name) in {"name", "teacher", "teacher name", "teachers"}:
            continue
        roster_names[normalise(name)] = name
        departments[normalise(name)] = str(row[1]).strip() if len(row) > 1 else ""

    spreadsheet = gc.open(spreadsheet_name)
    worksheets = spreadsheet.worksheets()
    # Read A1 (teacher name) and row 3 onwards (timetable) in the same batch.
    # Worksheet titles are used only to address ranges, not identify teachers.
    ranges = [
        "'" + worksheet.title.replace("'", "''") + "'!A1:H"
        for worksheet in worksheets
    ]

    timetable = {}
    invalid_sheets = {}
    seen_names = {}

    if worksheets:
        result = spreadsheet.values_batch_get(ranges)
        value_ranges = result.get("valueRanges", [])
        if len(value_ranges) != len(worksheets):
            raise ValueError("The batch response did not include every worksheet.")

        for value_range in value_ranges:
            values = value_range.get("values", [])
            # A1, not the worksheet title, contains the teacher's name.
            if not values or not values[0] or not normalise(values[0][0]):
                continue

            teacher_name = str(values[0][0]).strip()
            teacher_key = normalise(teacher_name)

            # Ignore teachers who are not on the authoritative roster.
            if teacher_key not in roster_names:
                continue

            # Do not accidentally overwrite or merge timetables if two tabs
            # claim the same teacher name. Exclude that teacher and flag it.
            if teacher_key in seen_names:
                first_name = seen_names[teacher_key]
                timetable.pop(first_name, None)
                invalid_sheets[first_name] = "Multiple worksheets have the same teacher name in A1."
                continue
            seen_names[teacher_key] = teacher_name

            try:
                # A1 and row 2 are metadata; row 3 is still the header.
                df = parse_teacher_sheet(values[2:])
                if df is None:
                    raise ValueError("Missing or invalid timetable headers on row 3.")
                timetable[teacher_name] = df
            except (ValueError, TypeError, OverflowError) as exc:
                invalid_sheets[teacher_name] = str(exc)

    loaded_names = {normalise(name) for name in timetable}
    invalid_names = {normalise(name) for name in invalid_sheets}
    for key, name in roster_names.items():
        if key not in loaded_names and key not in invalid_names:
            invalid_sheets[name] = "No valid teacher timetable tab was found."

    if not timetable:
        raise ValueError("No valid teacher timetables were found.")

    return timetable, departments, invalid_sheets


# Availability and swap search

def find_free_teachers(timetable, original_teacher, original_lesson):
    """Return all other teachers free at the selected lesson."""
    return sorted(
        (
            teacher_name
            for teacher_name in timetable
            if teacher_name != original_teacher and teacher_is_free(
                timetable, teacher_name, original_lesson["Day"],
                original_lesson["Start Time"], original_lesson["End Time"]
            )
        ),
        key=str.casefold,
    )


def find_same_class_teachers(timetable, original_teacher, original_lesson):
    """Return other teachers who teach at least one of the selected classes."""
    original_classes = split_classes(original_lesson["Class(es)"])
    return {
        teacher_name
        for teacher_name, df in timetable.items()
        if teacher_name != original_teacher
        and original_classes & get_teacher_classes(df)
    }


def find_swaps(timetable, original_teacher, original_lesson, free_same_class_teachers):
    """Search BOTH Odd and Even weeks for possible reciprocal swaps."""
    original_classes = split_classes(original_lesson["Class(es)"])
    original_periods = original_lesson["Periods"]
    if pd.isna(original_periods) or original_periods <= 0:
        return []

    swaps = []
    for other_teacher in free_same_class_teachers:
        # No same-week restriction.
        for _, lesson in timetable[other_teacher].iterrows():
            candidate_classes = split_classes(lesson["Class(es)"])
            common_classes = original_classes & candidate_classes
            if not common_classes:
                continue

            # Compare number of periods, not elapsed clock time.
            if pd.isna(lesson["Periods"]) or lesson["Periods"] != original_periods:
                continue

            if not teacher_is_free(
                timetable, original_teacher, lesson["Day"],
                lesson["Start Time"], lesson["End Time"]
            ):
                continue

            swaps.append({
                "Teacher": other_teacher,
                "Class": ", ".join(sorted(common_classes)),
                "Subject": lesson["Subject"],
                "Day": lesson["Day"],
                "Start Time": lesson["Start Time"],
                "End Time": lesson["End Time"],
                "Periods": lesson["Periods"],
                "Partial Class Match": original_classes != candidate_classes,
            })

    return sorted(swaps, key=lambda swap: (
        DAY_ORDER.index(swap["Day"]), swap["Start Time"], swap["Teacher"].casefold()
    ))


def analyse_lesson(timetable, departments, original_teacher, original_lesson):
    """Use one timetable source for swaps and all coverage suggestions."""
    free = set(find_free_teachers(timetable, original_teacher, original_lesson))
    same_class = find_same_class_teachers(timetable, original_teacher, original_lesson)
    free_same_class = sorted(free & same_class, key=str.casefold)

    department = departments.get(normalise(original_teacher), "")
    department_key = normalise(department)
    same_department = {
        name for name in free
        if department_key and normalise(departments.get(normalise(name), "")) == department_key
    }

    return {
        "swaps": find_swaps(
            timetable, original_teacher, original_lesson, free_same_class
        ),
        "department": department,
        "department_free": sorted(same_department, key=str.casefold),
        # Preserve the original distinction: same-department colleagues
        # are already shown above, so don't repeat them in this list.
        "class_free": sorted((free & same_class) - same_department, key=str.casefold),
        "class_busy": sorted(same_class - free, key=str.casefold),
    }


# Streamlit display

def lesson_label(lesson):
    return (
        f"{lesson['Start Time']:%H:%M}–{lesson['End Time']:%H:%M}"
        f" | {lesson['Class(es)']} | {lesson['Subject']}"
    )


def table_display(names):
    """Display every teacher, including when the list has an odd length."""
    if not names:
        st.write("None")
        return

    midpoint = (len(names) + 1) // 2
    for column, names_in_column in zip(st.columns(2), (names[:midpoint], names[midpoint:])):
        with column:
            for name in names_in_column:
                st.write(name)


def show_lesson_swap_options(timetable, departments, teacher, original_lesson):
    results = analyse_lesson(timetable, departments, teacher, original_lesson)

    st.divider()
    st.subheader("Proposed Swaps")
    st.markdown(f"**{original_lesson['Class(es)']} — {original_lesson['Subject']}**")
    periods = original_lesson["Periods"]
    period_label = f" ({periods:g} periods)" if pd.notna(periods) else ""
    st.write(
        f"{original_lesson['Day']}, "
        f"{original_lesson['Start Time']:%H:%M}–{original_lesson['End Time']:%H:%M}"
        f"{period_label}"
    )

    if pd.isna(periods) or periods <= 0:
        st.warning("This lesson has no valid period count; reciprocal swap suggestions are unavailable.")
    elif not results["swaps"]:
        st.info("No reciprocal lesson swaps were found.")
    else:
        for swap in results["swaps"]:
            message = (
                f"**{swap['Teacher']}** — {swap['Subject']} with {swap['Class']}  \n"
                f"{swap['Day']}, {swap['Start Time']:%H:%M}–{swap['End Time']:%H:%M}"
                f" ({swap['Periods']:g} periods)"
            )
            if swap["Partial Class Match"]:
                st.warning(message + "  \nThis match is part of a banded lesson — check the other bands before arranging this swap.")
            else:
                st.success(message)

    st.subheader("Other Possibilities to Explore")

    st.markdown("#### Teachers from my Department who are available during the lesson")
    st.write("If you need a colleague from the same department to look after your class...")
    if results["department"]:
        st.markdown(f"**{results['department']}**")
        table_display(results["department_free"])
    else:
        st.info("Your department was not found in TeacherList.")

    st.markdown("#### Other available teachers who teach the class")
    st.write("If you decide you can give the lesson away...")
    table_display(results["class_free"])

    st.markdown("#### Other teachers who teach the class")
    st.write(
        "These teachers are not available during your lesson, "
        "but you may wish to consider them for a multi-way swap."
    )
    table_display(results["class_busy"])


def main():
    st.set_page_config(page_title="Lesson Swap Generator (LSG)", page_icon="🔄", layout="wide")
    st.sidebar.page_link("Meetable.py", label="Meetable")
    st.sidebar.page_link("pages/Calendify.py", label="***NEW*** Calendify")
    st.sidebar.page_link("pages/Lesson Swap Generator.py", label="***NEW*** Lesson Swap Generator")

    st.title("Lesson Swap Generator (LSG)")
    st.write(
        "Find potential lesson swaps when you are scheduled to be out of school, "
        "or identify colleagues for lesson coverage and multi-way swaps."
    )
    st.markdown("This app is currently available for: :red[**Term 1 2027**] (Ver2.7, 30 December 2026)")
    
    st.markdown(":blue[**Disclaimer:**]")
    st.markdown(
        ":blue[The suggestions are a first cut based on the individual teacher timetables. "
        "They do not account for co-teacher availability, ad hoc meetings, "
        "public holidays or other commitments. Please confirm the proposed dates and "
        "availability with the teachers involved, especially for cross-week swaps.]"
    )
    st.divider()

    try:
        timetable, departments, invalid_sheets = load_data(
            TIMETABLE_NAME, TEACHER_LIST_NAME, TEACHER_LIST_TAB
        )
    except (gspread.exceptions.GSpreadException, ValueError, KeyError) as exc:
        st.error(f"Unable to load the timetable: {exc}")
        return

    # List only teachers with loaded timetables; never presume missing data is free.
    missing_departments = [
        name for name in timetable if not departments.get(normalise(name))
    ]
    if invalid_sheets:
        st.warning(
            f"{len(invalid_sheets)} teacher timetable(s) could not be loaded. "
            "They are excluded from suggestions; see Timetable data checks."
        )
    if invalid_sheets or missing_departments:
        with st.expander("Timetable data checks"):
            if invalid_sheets:
                st.warning("These worksheets were excluded because their timetable data is invalid:")
                for name, reason in invalid_sheets.items():
                    st.write(f"{name}: {reason}")
            if missing_departments:
                st.write("Teachers without a department in TeacherList:")
                st.write(", ".join(sorted(missing_departments, key=str.casefold)))

    st.subheader("Enter Lesson to Swap")
    teacher_toswap = st.selectbox(
    "Select your name...",
    sorted(timetable, key=str.casefold),
    index=None,
    placeholder="Select your name"
    )

    if teacher_toswap is None:
        return

    df = timetable[teacher_toswap]
    # Only actual lessons with classes are selectable; non-teaching commitments
    # still count as busy when checking teacher availability.
    lessons = df[df["Class(es)"].map(lambda value: bool(split_classes(value)))]
    days = [day for day in DAY_ORDER if day in set(lessons["Day"])]
    if not days:
        st.info("No class lessons are available for this teacher.")
        return

    day = st.selectbox("Select the lesson day...", days, key=f"lsg_day:{teacher_toswap}")
    day_lessons = lessons[lessons["Day"] == day].sort_values(
        ["Start Time", "End Time"], kind="stable"
    )
    lesson_index = st.selectbox(
        "Select the lesson to swap...",
        options=day_lessons.index.tolist(),
        format_func=lambda index: lesson_label(day_lessons.loc[index]),
        key=f"lsg_lesson:{teacher_toswap}:{day}",
    )

    original_lesson = day_lessons.loc[lesson_index]
    if st.button("Click to see who is free!"):
        show_lesson_swap_options(timetable, departments, teacher_toswap, original_lesson)


if __name__ == "__main__":
    main()
