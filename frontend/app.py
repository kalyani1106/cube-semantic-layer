import json
import time
from typing import Any
import httpx
import pandas as pd
import streamlit as st

# Configure Page
st.set_page_config(
    page_title="AI Semantic Layer Explorer",
    page_icon="⚡",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Custom Styling
st.markdown(
    """
    <style>
    .main-title {
        font-size: 2.2rem;
        font-weight: 700;
        margin-bottom: 0.2rem;
        color: var(--text-color, #1E293B);
    }
    .sub-title {
        font-size: 1.05rem;
        color: var(--text-color, #64748B);
        opacity: 0.8;
        margin-bottom: 1.5rem;
    }
    .metric-badge {
        display: inline-block;
        padding: 0.25rem 0.6rem;
        border-radius: 9999px;
        font-size: 0.8rem;
        font-weight: 600;
        margin-right: 0.5rem;
    }
    .badge-success { background-color: rgba(34, 197, 94, 0.2); color: #22c55e; border: 1px solid rgba(34, 197, 94, 0.4); }
    .badge-ambiguous { background-color: rgba(234, 179, 8, 0.2); color: #eab308; border: 1px solid rgba(234, 179, 8, 0.4); }
    .badge-unsupported { background-color: rgba(148, 163, 184, 0.2); color: #94a3b8; border: 1px solid rgba(148, 163, 184, 0.4); }
    .badge-error { background-color: rgba(239, 68, 68, 0.2); color: #ef4444; border: 1px solid rgba(239, 68, 68, 0.4); }
    .chat-card {
        border: 1px solid var(--border-color, rgba(148, 163, 184, 0.25));
        border-radius: 0.75rem;
        padding: 1.25rem;
        margin-bottom: 1.25rem;
        background-color: var(--secondary-background-color, rgba(255, 255, 255, 0.05));
        box-shadow: 0 1px 3px rgba(0,0,0,0.05);
    }
    </style>
    """,
    unsafe_allow_html=True,
)

# ---------------------------------------------------------
# Sidebar Configuration & Health Telemetry
# ---------------------------------------------------------
with st.sidebar:
    st.title("⚙️ System Control")
    api_base_url = st.text_input("FastAPI Base URL", value="http://127.0.0.1:8000")
    request_timeout = st.slider("Request Timeout (seconds)", min_value=10, max_value=180, value=90)

    st.markdown("---")
    st.subheader("🔐 Access Control (RBAC / RLS)")
    selected_role = st.selectbox(
        "User Role (`group`)",
        options=["admin", "analyst", "viewer", "manager", "none"],
        index=0,
        help="Select the Cube RBAC group embedded in the signed JWT securityContext.",
    )
    dept_options = ["None", "Sales", "HR", "Finance"]
    default_dept_idx = 0 if selected_role == "admin" else 1
    selected_dept = st.selectbox(
        "Department (`RLS`)",
        options=dept_options,
        index=default_dept_idx,
        help="Required by Cube queryRewrite for non-admin roles (Sales, HR, Finance).",
    )
    active_dept = None if selected_dept == "None" else selected_dept
    meta_params: dict[str, str] = {"role": selected_role}
    if active_dept:
        meta_params["department"] = active_dept

    st.markdown("---")
    st.subheader("System Health")

    # Probe Backend & Cube Health
    backend_ok = False
    cube_ok = False
    metadata_summary: dict[str, Any] = {}

    try:
        with httpx.Client(base_url=api_base_url, timeout=5) as client:
            health_res = client.get("/health")
            if health_res.status_code == 200 and health_res.json().get("status") == "ok":
                backend_ok = True

            meta_res = client.get("/metadata", params=meta_params)
            if meta_res.status_code == 200:
                metadata_summary = meta_res.json()
                cube_ok = True
    except Exception:
        backend_ok = False
        cube_ok = False

    col_h1, col_h2 = st.columns(2)
    with col_h1:
        if backend_ok:
            st.success("API: Live")
        else:
            st.error("API: Offline")
    with col_h2:
        if cube_ok:
            st.success("Cube: Live")
        else:
            st.error("Cube: Offline")

    # Fetch Provider details
    active_provider = "gemini"
    try:
        with httpx.Client(base_url=api_base_url, timeout=3) as client:
            prov_res = client.get("/provider")
            if prov_res.status_code == 200:
                active_provider = prov_res.json().get("ai_provider", "gemini")
    except Exception:
        pass

    st.caption(f"🧠 **AI Provider:** `{active_provider.upper()}` (Google Gemini Free Tier)")
    st.caption("🗄️ **Active Data Source:** `MySQL (Mall_Database)`")
    st.caption(f"👤 **Active Security Context:** `role={selected_role}`" + (f", `dept={active_dept}`" if active_dept else ""))

    if st.button("🔄 Refresh Semantic Metadata"):
        try:
            with httpx.Client(base_url=api_base_url, timeout=10) as client:
                ref_res = client.post("/metadata/refresh", params=meta_params)
                if ref_res.status_code == 200:
                    st.toast("Metadata cache successfully refreshed!", icon="✅")
                    metadata_summary = ref_res.json()
                else:
                    st.toast(f"Refresh failed: {ref_res.status_code}", icon="⚠️")
        except Exception as e:
            st.toast(f"Error: {e}", icon="🚨")

    # Display Semantic Model Scope
    if metadata_summary:
        st.markdown("---")
        st.subheader("Semantic Catalog")
        cubes = metadata_summary.get("cubes", [])
        st.caption(f"**Models ({len(cubes)}):** {', '.join(cubes)}")
        with st.expander("Available Measures"):
            for m in metadata_summary.get("measures", []):
                st.code(m, language="text")
        with st.expander("Available Dimensions"):
            for d in metadata_summary.get("dimensions", []):
                st.code(d, language="text")

    st.markdown("---")
    if st.button("🗑️ Clear Chat History"):
        st.session_state.messages = []
        st.rerun()

# ---------------------------------------------------------
# State Management
# ---------------------------------------------------------
if "messages" not in st.session_state:
    st.session_state.messages = []

# ---------------------------------------------------------
# Header Section
# ---------------------------------------------------------
st.markdown('<div class="main-title">⚡ AI Semantic Layer Explorer</div>', unsafe_allow_html=True)
st.markdown(
    '<div class="sub-title">Generic, metadata-driven natural language analytics powered by Cube Core, MySQL (Mall_Database), and Google Gemini Free API.</div>',
    unsafe_allow_html=True,
)

# ---------------------------------------------------------
# Example Prompt Helpers
# ---------------------------------------------------------
st.markdown("##### 💡 Try an Analytical Question")
example_col1, example_col2, example_col3 = st.columns(3)

prompt_to_submit = None

with example_col1:
    st.caption("🛍️ **Sales & Retail Stores**")
    if st.button("💰 Highest revenue category"):
        prompt_to_submit = "Which product category generated the highest sales revenue?"
    if st.button("📦 Total orders count"):
        prompt_to_submit = "How many orders were placed?"
    if st.button("🏬 Mall stores & floor space"):
        prompt_to_submit = "How many stores are in the mall and what is the total square feet?"

with example_col2:
    st.caption("👥 **HR & Customer Sentiment**")
    if st.button("💼 IT department salary"):
        prompt_to_submit = "What is the total salary paid to employees in the IT department?"
    if st.button("🏙️ Customers by city"):
        prompt_to_submit = "How many customers do we have in each city?"
    if st.button("⭐ Product review ratings"):
        prompt_to_submit = "What is the average customer rating for each product?"

with example_col3:
    st.caption("🎫 **Inventory & Operations**")
    if st.button("📊 Store inventory stock"):
        prompt_to_submit = "What is the total stock quantity for each product?"
    if st.button("🎫 Tickets by channel & satisfaction"):
        prompt_to_submit = "What is the count of support tickets and average satisfaction by channel?"
    if st.button("📱 Tickets by device (JSON telemetry)"):
        prompt_to_submit = "How many support tickets came from each device category?"

st.markdown("---")

# ---------------------------------------------------------
# Chat Rendering Functions
# ---------------------------------------------------------
def render_visualization(cube_query: dict[str, Any], results: list[dict[str, Any]]):
    """Dynamically determine and render the optimal visualization based on returned data structure."""
    if not results:
        return

    df = pd.DataFrame(results)
    if df.empty:
        return

    dimensions = cube_query.get("dimensions", []) or []
    time_dims = cube_query.get("timeDimensions", []) or []
    dim_cols = set(dimensions)
    for td in time_dims:
        if td.get("dimension"):
            dim_cols.add(td["dimension"])

    # Attempt to convert non-dimension metric columns to numeric; keep explicit dimensions intact if needed
    for col in df.columns:
        if col in dim_cols:
            continue
        try:
            df[col] = pd.to_numeric(df[col])
        except (ValueError, TypeError):
            pass

    numeric_cols = [c for c in df.select_dtypes(include=["number"]).columns.tolist() if c not in dim_cols]
    if not numeric_cols:
        # Fallback if a numeric dimension was requested without measures
        for col in df.columns:
            try:
                df[col] = pd.to_numeric(df[col])
            except (ValueError, TypeError):
                pass
        numeric_cols = df.select_dtypes(include=["number"]).columns.tolist()

    string_cols = df.select_dtypes(include=["object", "string"]).columns.tolist()

    # Case 1: Single KPI / Single Row
    if len(df) == 1 and len(numeric_cols) >= 1 and not dimensions and not time_dims:
        metric_col = numeric_cols[0]
        val = df[metric_col].iloc[0]
        st.metric(label=metric_col, value=f"{val:,.2f}" if isinstance(val, float) else f"{val:,}")
        return

    # Case 2: Time Series / Trend
    time_col = None
    if time_dims:
        time_dim_name = time_dims[0].get("dimension")
        # Find matching column in df (could be time_dim_name or time_dim_name.<granularity>)
        for col in df.columns:
            if time_dim_name and time_dim_name in col:
                time_col = col
                break

    if time_col:
        plot_cols = [c for c in numeric_cols if c != time_col]
        if plot_cols:
            st.markdown("**📈 Time Trend Visualization**")
            chart_df = df.set_index(time_col)[plot_cols]
            st.line_chart(chart_df)
            return

    # Case 3: Categorical Breakdown / Comparison (1 Dimension + Numeric Measures)
    if dimensions and numeric_cols:
        primary_dim = None
        for d in dimensions:
            if d in df.columns:
                primary_dim = d
                break
        if not primary_dim and string_cols:
            primary_dim = string_cols[0]

        if primary_dim:
            plot_cols = [c for c in numeric_cols if c != primary_dim]
            if plot_cols:
                st.markdown(f"**📊 Comparison across `{primary_dim}`**")
                chart_df = df.assign(**{primary_dim: df[primary_dim].astype(str)}).set_index(primary_dim)[plot_cols]
                st.bar_chart(chart_df)
                return

def suggest_followups(cube_query: dict[str, Any], catalog: dict[str, Any]) -> list[str]:
    """Generate contextual follow-up questions from the query components."""
    suggestions = []
    measures = cube_query.get("measures", [])
    dimensions = cube_query.get("dimensions", [])

    if any("revenue" in m for m in measures):
        if not any("category" in d for d in dimensions):
            suggestions.append("Which product category generated the most revenue?")
        if not any("city" in d for d in dimensions):
            suggestions.append("Compare total sales revenue across customer cities.")
        if not cube_query.get("timeDimensions"):
            suggestions.append("Show monthly revenue trends for the available period.")

    if any("salary" in m for m in measures):
        if not any("department" in d for d in dimensions):
            suggestions.append("Compare average salary across all departments.")
        suggestions.append("Which 2 departments have the lowest average salary?")

    if any("customers.count" in m for m in measures):
        suggestions.append("Compare order counts and revenue by customer city.")

    return suggestions[:3]

# ---------------------------------------------------------
# Render Existing Conversation History
# ---------------------------------------------------------
for msg in st.session_state.messages:
    with st.chat_message("user"):
        st.write(msg["question"])

    with st.chat_message("assistant"):
        status = msg.get("status")

        if status == "success":
            st.markdown(
                f'<span class="metric-badge badge-success">Success</span> '
                f'<span class="metric-badge badge-unsupported">{msg.get("row_count", 0)} Rows</span>',
                unsafe_allow_html=True,
            )
            if msg.get("explanation"):
                st.info(msg["explanation"])

            # Data Table
            results = msg.get("results", [])
            if results:
                df = pd.DataFrame(results)
                st.dataframe(df, width="stretch")
                render_visualization(msg.get("generated_cube_query", {}), results)
            else:
                st.warning("Query executed successfully, but no matching records were found in the database.")

            # Expandable Technical Query Details
            with st.expander("🔍 Technical Query Details (Cube JSON)"):
                st.json(msg.get("generated_cube_query", {}))

            # Follow-ups
            followups = msg.get("followups", [])
            if followups:
                st.markdown("**Suggested Follow-ups:**")
                f_cols = st.columns(len(followups))
                for idx, fu in enumerate(followups):
                    with f_cols[idx]:
                        st.caption(f"💡 {fu}")

        elif status == "ambiguous":
            st.markdown(
                '<span class="metric-badge badge-ambiguous">Ambiguous Question</span>',
                unsafe_allow_html=True,
            )
            st.warning(f"**Clarification Required:** {msg.get('detail')}")

        elif status == "unsupported":
            st.markdown(
                '<span class="metric-badge badge-unsupported">Unsupported Metric</span>',
                unsafe_allow_html=True,
            )
            st.info(f"**Semantic Model Limitation:** {msg.get('detail')}")

        else:
            st.markdown(
                '<span class="metric-badge badge-error">Error</span>',
                unsafe_allow_html=True,
            )
            st.error(f"**Request Failed:** {msg.get('detail')}")

# ---------------------------------------------------------
# Chat Input & Query Execution
# ---------------------------------------------------------
user_query = st.chat_input("Ask a question about revenue, customers, products, employees, or business metrics...")
if prompt_to_submit:
    user_query = prompt_to_submit

if user_query:
    # Display user message immediately
    with st.chat_message("user"):
        st.write(user_query)

    with st.chat_message("assistant"):
        with st.spinner("Analyzing semantic metadata & planning Cube query with AI..."):
            start_time = time.time()
            try:
                ask_payload: dict[str, Any] = {
                    "question": user_query,
                    "role": selected_role,
                }
                if active_dept:
                    ask_payload["department"] = active_dept
                with httpx.Client(base_url=api_base_url, timeout=request_timeout) as client:
                    response = client.post("/ask", json=ask_payload)

                elapsed = time.time() - start_time

                if response.status_code == 200:
                    data = response.json()
                    cube_query = data.get("generated_cube_query", {})
                    results = data.get("results", [])
                    row_count = data.get("row_count", len(results))
                    explanation = data.get("explanation", "")
                    followups = suggest_followups(cube_query, metadata_summary)

                    msg_data = {
                        "question": user_query,
                        "status": "success",
                        "explanation": explanation,
                        "generated_cube_query": cube_query,
                        "results": results,
                        "row_count": row_count,
                        "elapsed": elapsed,
                        "followups": followups,
                    }
                    st.session_state.messages.append(msg_data)

                    st.markdown(
                        f'<span class="metric-badge badge-success">Success</span> '
                        f'<span class="metric-badge badge-unsupported">{row_count} Rows</span> '
                        f'<span class="metric-badge badge-unsupported">{elapsed:.1f}s</span>',
                        unsafe_allow_html=True,
                    )
                    if explanation:
                        st.info(explanation)

                    if results:
                        df = pd.DataFrame(results)
                        st.dataframe(df, width="stretch")
                        render_visualization(cube_query, results)
                    else:
                        st.warning("Query executed successfully, but returned 0 rows.")

                    with st.expander("🔍 Technical Query Details (Cube JSON)"):
                        st.json(cube_query)

                    if followups:
                        st.markdown("**Suggested Follow-ups:**")
                        f_cols = st.columns(len(followups))
                        for idx, fu in enumerate(followups):
                            with f_cols[idx]:
                                st.caption(f"💡 {fu}")

                elif response.status_code == 422:
                    detail = response.json().get("detail", "Request validation failed.")
                    status_type = "unsupported" if "unsupported calculation" in detail.lower() else "ambiguous"

                    msg_data = {
                        "question": user_query,
                        "status": status_type,
                        "detail": detail,
                        "elapsed": elapsed,
                    }
                    st.session_state.messages.append(msg_data)

                    if status_type == "ambiguous":
                        st.markdown(
                            '<span class="metric-badge badge-ambiguous">Ambiguous Question</span>',
                            unsafe_allow_html=True,
                        )
                        st.warning(f"**Clarification Required:** {detail}")
                    else:
                        st.markdown(
                            '<span class="metric-badge badge-unsupported">Unsupported Metric</span>',
                            unsafe_allow_html=True,
                        )
                        st.info(f"**Semantic Model Limitation:** {detail}")

                else:
                    detail = response.text
                    try:
                        detail = response.json().get("detail", detail)
                    except Exception:
                        pass

                    msg_data = {
                        "question": user_query,
                        "status": "error",
                        "detail": f"HTTP {response.status_code}: {detail}",
                        "elapsed": elapsed,
                    }
                    st.session_state.messages.append(msg_data)
                    st.markdown(
                        '<span class="metric-badge badge-error">Error</span>',
                        unsafe_allow_html=True,
                    )
                    st.error(f"**Request Failed:** {detail}")

            except httpx.ConnectError:
                st.error(f"🚨 Could not connect to FastAPI server at `{api_base_url}`. Please verify it is running.")
            except httpx.TimeoutException:
                st.error(f"⏳ Request timed out after {request_timeout} seconds.")
            except Exception as ex:
                st.error(f"🚨 Unexpected error: {ex}")
