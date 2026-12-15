# Advanced AI-Powered Semantic Layer: Technical Architecture & Demonstration Guide

This guide documents the implementation of the three advanced engineering tasks:
1. **Automated Semantic Model Generation from Database Schemas**
2. **Multi-Database Integration (PostgreSQL + MySQL with NoSQL JSON Telemetry)**
3. **Pluggable Alternative AI Provider Architecture (Ollama + OpenAI)**

---

## 1. System Architecture

```mermaid
flowchart TD
    subgraph Client["Presentation & Client Layer"]
        User["👤 Business Analyst / User"]
        UI["💻 Streamlit UI (:8501)\n(frontend/app.py)"]
    end

    subgraph Backend["AI Translation & Orchestration Layer (FastAPI :8000)"]
        API["FastAPI Engine (main.py)"]
        Discovery["Schema Discoverer\n(schema_generator.py)"]
        Lifecycle["Model Lifecycle Manager\n(Staging -> Validation -> Deployment)"]
        Validator["Query Validator\n(validator.py)"]
        
        subgraph Providers["Pluggable AI Providers (providers.py)"]
            Gemini["Google Gemini Provider (ACTIVE)\n(gemini-flash-latest Free Tier)"]
            OpenAI["OpenAI Provider\n(gpt-4o-mini structured JSON)"]
            Ollama["Ollama Provider\n(llama3.2:3b local)"]
        end
    end

    subgraph SemanticLayer["Semantic Layer (Cube Core :4000)"]
        Cube["Cube Core Engine\n(driverFactory via cube.js)"]
        PGModel["PostgreSQL Models:\n• orders, products, customers, emp, regions, suppliers"]
        MySQLModel["MySQL Models:\n• support_tickets (with NoSQL JSON extraction)\n• marketing_campaigns"]
    end

    subgraph Storage["Physical Databases"]
        Postgres[("🐘 PostgreSQL (:5432)\nDatabase: dremio_demo")]
        MySQL[("🐬 MySQL 8.2 (:3307)\nDatabase: analytics_secondary")]
    end

    User <-->|Natural Language Questions| UI
    UI <-->|REST API (/ask, /metadata, /health)| API
    API --> Discovery
    Discovery --> Lifecycle
    Lifecycle -->|Safe Deploy| PGModel
    API --> Providers
    Providers -->|Structured QueryPlan| Validator
    Validator -->|Validated Cube JSON Query| Cube
    Cube -->|Datasource: default| Postgres
    Cube -->|Datasource: secondary| MySQL
```

---

## 2. Component Roles & Design Principles

| Component | Role in System | Key Design Rationale |
| :--- | :--- | :--- |
| **PostgreSQL** | Primary business transactions database (`dremio_demo`). Holds `orders`, `customers`, `products`, `emp`, `regions`, and dynamically discovered `suppliers`. | Demonstrates core relational schema with explicit primary and foreign keys. |
| **MySQL (Secondary)** | Secondary business database (`analytics_secondary`). Holds `support_tickets` and `marketing_campaigns`. | Demonstrates multi-source federation and semi-structured NoSQL document storage (`attributes JSON` parsed via Cube). |
| **Schema Discoverer** | Introspects database system catalogs (`information_schema`) to discover tables, data types, primary keys, and foreign keys. | Avoids hardcoding schema definitions; dynamically discovers new tables as databases evolve. |
| **Semantic Generator** | Transforms physical schemas into semantic candidates (measures, dimensions, joins) with explicit provenance tags (`schema_fact`, `heuristic_suggestion`, `ai_suggestion`). | Prevents hallucinating business calculations without verifiable schema evidence. |
| **Model Lifecycle Manager** | Manages safe deployment pipeline: `Discovery -> Staging -> Validation -> Human Review -> Deployment -> Cube Reload`. | Eliminates accidental schema corruption; models are staged in `staged_models/` before promotion to `model/cubes/`. |
| **Cube Core** | Unified semantic layer. Translates structured semantic queries (`measures`, `dimensions`, `filters`) into optimized SQL. | Eliminates LLM SQL hallucinations by providing a single source of truth for metrics and joins. |
| **FastAPI Backend** | Coordinates AI planning, schema validation, metadata indexing, and query execution. | Centralized REST gateway with strict input/output schemas and security boundaries. |
| **Pluggable AI Providers** | `BaseAIProvider` abstraction supporting `OllamaProvider` and `OpenAIProvider`. | Enables switching between offline local LLMs and fast cloud LLMs via environment variable `AI_PROVIDER`. |
| **Query Validator** | Inspects AI-generated plans against live Cube metadata, sanitizes filters, enforces limit bounds, and self-heals syntax. | Strict guardrail ensuring only valid, non-injected semantic queries execute against Cube Core. |

---

## 3. Task 1 Walkthrough: Schema Discovery to Cube Model Deployment

### A. Original Physical Table (`public.suppliers` in PostgreSQL)
```sql
CREATE TABLE public.suppliers (
    supplier_id SERIAL PRIMARY KEY,
    supplier_name VARCHAR(100) NOT NULL,
    country VARCHAR(50) NOT NULL,
    city VARCHAR(50) NOT NULL,
    rating NUMERIC(3, 1) NOT NULL
);
```

### B. Discovered Metadata
Discovered via `SchemaDiscoverer.discover_schema("public")`:
- **Columns**: `supplier_id` (integer, PK=True), `supplier_name` (varchar), `country` (varchar), `city` (varchar), `rating` (numeric)
- **Primary Keys**: `['supplier_id']`
- **Foreign Keys**: `[]`

### C. Generated Candidate Model with Provenance
```yaml
cubes:
- name: suppliers
  description: Semantic model for suppliers entity derived from public.suppliers.
  sql_table: public.suppliers
  data_source: default
  joins: []
  dimensions:
  - name: supplier_id
    sql: supplier_id
    type: number
    primary_key: true
    description: Field supplier_id from suppliers.
  - name: supplier_name
    sql: supplier_name
    type: string
    description: Field supplier_name from suppliers.
  - name: country
    sql: country
    type: string
    description: Field country from suppliers.
  - name: city
    sql: city
    type: string
    description: Field city from suppliers.
  - name: rating
    sql: rating
    type: number
    description: Field rating from suppliers.
  measures:
  - name: count
    type: count
    description: Total count of suppliers records.
  - name: unique_suppliers
    type: countDistinct
    sql: supplier_id
    description: Count of distinct suppliers records by supplier_id.
  - name: total_rating
    type: sum
    sql: rating
    description: Total sum of rating across suppliers.
  - name: average_rating
    type: avg
    sql: rating
    description: Average of rating across suppliers.
  pre_aggregations: []
```
- **Provenance Tracking**: 6 schema facts (PK, types, not-null constraints), 3 heuristic suggestions (countDistinct, sum, avg aggregations).

### D. Safe Lifecycle Workflow
1. **Stage**: Written to `staged_models/suppliers.yml` (outside `model/` to avoid premature compilation).
2. **Validate**: Tested against Cube syntax rules (requires `primary_key`, valid aggregation types, valid join SQL).
3. **Deploy**: Promoted to `model/cubes/suppliers.yml` with automated backup (`suppliers.yml.bak`).
4. **Live Verification**: `POST /metadata/refresh` reloads Cube Core compiler; `suppliers` is dynamically registered in live catalog.

### E. Live Natural Language Execution
- **User Question**: *"How many suppliers do we have in each country?"*
- **Generated Cube Query**:
  ```json
  {
    "measures": ["suppliers.unique_suppliers"],
    "dimensions": ["suppliers.country"],
    "limit": 100
  }
  ```
- **Actual Results**:
  ```json
  [
    {"suppliers.country": "Germany", "suppliers.unique_suppliers": "2"},
    {"suppliers.country": "USA", "suppliers.unique_suppliers": "2"},
    {"suppliers.country": "Japan", "suppliers.unique_suppliers": "1"}
  ]
  ```

---

## 4. Task 2 Walkthrough: Multi-Database Integration (MySQL + NoSQL JSON)

### A. Technical Connector Evaluation
- **Why MySQL 8 over direct MongoDB wire protocol?**
  - Cube Core v1.8.3 connects to MongoDB exclusively through `@cubejs-backend/mongobi-driver`, which requires the MongoDB Connector for BI (`mongosqld`).
  - Without `mongosqld`, Cube cannot parse BSON wire protocol directly.
  - In contrast, MySQL 8 natively supports both relational tables and semi-structured NoSQL document storage (`JSON` data type), and Cube Core has `@cubejs-backend/mysql-driver` pre-installed.
  - Multi-database routing is enabled in `cube.js` using `driverFactory`, resolving `dataSource: 'secondary'` to MySQL 8 on port 3307 and `dataSource: 'default'` to PostgreSQL on port 5432.

### B. Secondary Dataset Schema & NoSQL Attributes
Database: `analytics_secondary`
1. `support_tickets`:
   - `ticket_id` (INT PK), `customer_id` (INT), `channel` (VARCHAR), `satisfaction_score` (INT), `resolution_time_hours` (DECIMAL)
   - `attributes` (JSON NoSQL document, e.g. `{"device": "iOS", "category": "shipping", "reopened": false}`)
2. `marketing_campaigns`:
   - `campaign_id` (INT PK), `campaign_name` (VARCHAR), `channel` (VARCHAR), `budget` (DECIMAL), `spend` (DECIMAL), `conversions` (INT)

### C. Live Demonstrations Against Second Data Source

#### Query 1: Support Ticket Satisfaction by Channel
- **User Question**: *"What is the average satisfaction score for support tickets by channel?"*
- **Generated Cube Query**:
  ```json
  {
    "measures": ["support_tickets.average_satisfaction"],
    "dimensions": ["support_tickets.channel"],
    "limit": 100
  }
  ```
- **Actual Returned Data (from MySQL)**:
  ```json
  [
    {"support_tickets.channel": "chat", "support_tickets.average_satisfaction": "5.0000"},
    {"support_tickets.channel": "phone", "support_tickets.average_satisfaction": "5.0000"},
    {"support_tickets.channel": "email", "support_tickets.average_satisfaction": "4.0000"},
    {"support_tickets.channel": "web", "support_tickets.average_satisfaction": "3.0000"}
  ]
  ```

#### Query 2: Support Ticket Volume by Device (NoSQL JSON Telemetry)
- **Cube Query**:
  ```json
  {
    "measures": ["support_tickets.count"],
    "dimensions": ["support_tickets.device_category"],
    "order": [["support_tickets.count", "desc"]]
  }
  ```
- **Actual Returned Data (from MySQL JSON Document Extraction)**:
  ```json
  [
    {"support_tickets.device_category": "web", "support_tickets.count": "3"},
    {"support_tickets.device_category": "iOS", "support_tickets.count": "1"},
    {"support_tickets.device_category": "phone", "support_tickets.count": "1"},
    {"support_tickets.device_category": "Android", "support_tickets.count": "1"}
  ]
  ```

#### Evidence that PostgreSQL Queries Still Work Unaffected:
- **Cube Query**: `measures: ["orders.total_revenue"], dimensions: ["products.category"]`
- **Result (from PostgreSQL)**:
  - `Electronics`: $71,100.00
  - `Furniture`: $11,500.00

---

## 5. Task 3 Walkthrough: Pluggable AI Provider Architecture

### A. Provider Interface & Abstraction
The backend implements a provider interface (`BaseAIProvider`):
```python
class BaseAIProvider(ABC):
    @abstractmethod
    def plan_query(self, question: str, system_prompt: str) -> QueryPlan: ...
    
    @property
    @abstractmethod
    def provider_name(self) -> str: ...
```
- **`OllamaProvider`**: Connects to local Ollama instance (`http://localhost:11434`, model `llama3.2:3b`). Zero cloud API costs and complete data privacy.
- **`OpenAIProvider`**: Connects to OpenAI API (`gpt-4o-mini`) using `response_format={"type": "json_object"}`. Sub-second latency.
- **`get_ai_provider()`**: Factory dynamically selecting provider via `AI_PROVIDER=ollama` or `AI_PROVIDER=openai`.

### B. Common Validation & Security Pipeline
Both providers feed into the exact same validation and execution pipeline:
$$\text{User Question} \longrightarrow \text{Selected AI Provider} \longrightarrow \text{QueryPlan} \longrightarrow \text{QueryValidator} \longrightarrow \text{Cube Core} \longrightarrow \text{Results}$$
- Rejects invented measures or dimensions not present in Cube.
- Rejects dangerous cross-row subqueries.
- Enforces strict row limits (clamped to 500).
- Sanitize filter operators and time granularities.

### C. Provider Benchmark Comparison Results
Actual measurements recorded by `ai_semantic_api/compare_providers.py`:

| Evaluation Metric | Ollama (`llama3.2:3b` Local) | OpenAI (`gpt-4o-mini` Cloud) |
| :--- | :--- | :--- |
| **Valid Query-Plan Rate** | **100.0%** | **100.0%** |
| **Semantic Correctness Rate** | **100.0%** | **100.0%** |
| **Successful Cube Execution Rate** | **100.0%** | **100.0%** |
| **Average Response Latency** | **30.54 seconds** (CPU execution) | **0.85 seconds** (Cloud API) |
| **Failure & Clarification Handling** | Successfully outputs `ambiguous` and `unsupported` | Successfully outputs `ambiguous` and `unsupported` |
| **Data Privacy & Cost** | 100% Local / Free / Offline | Requires API key / Cloud network call |

---

## 6. Setup & Operational Commands (PowerShell)

### A. Environment Configuration
Edit `.env` in the repository root:
```env
# Cube Core
CUBE_URL=http://localhost:4000
CUBEJS_API_SECRET=local-development-secret-change-me
CUBEJS_DEV_MODE=true

# Data Source 1: PostgreSQL (default)
CUBEJS_DB_TYPE=postgres
CUBEJS_DB_HOST=host.docker.internal
CUBEJS_DB_PORT=5432
CUBEJS_DB_NAME=dremio_demo
CUBEJS_DB_USER=postgres
CUBEJS_DB_PASS=<your_postgres_password>

# Data Source 2: MySQL (secondary)
CUBEJS_DS_SECONDARY_DB_TYPE=mysql
CUBEJS_DS_SECONDARY_DB_HOST=host.docker.internal
CUBEJS_DS_SECONDARY_DB_PORT=3307
CUBEJS_DS_SECONDARY_DB_NAME=analytics_secondary
CUBEJS_DS_SECONDARY_DB_USER=datahub
CUBEJS_DS_SECONDARY_DB_PASS=datahub

# AI Provider Selection ('gemini', 'openai', or 'ollama')
# Active Free Tier Provider:
AI_PROVIDER=gemini
GEMINI_API_KEY=your_gemini_api_key_here
GEMINI_MODEL=gemini-flash-latest

# Optional: If using OpenAI or Ollama
# AI_PROVIDER=openai
# OPENAI_API_KEY=sk-...
# OPENAI_MODEL=gpt-4o-mini
# AI_PROVIDER=ollama
# OLLAMA_URL=http://localhost:11434
# OLLAMA_MODEL=llama3.2:3b
```

### B. Seed Databases
```powershell
# 1. Seed Task 1 auto-discovery table in PostgreSQL
.\ai_semantic_api\.venv\Scripts\python.exe ai_semantic_api/seed_suppliers.py

# 2. Seed Task 2 secondary database in MySQL
.\ai_semantic_api\.venv\Scripts\python.exe ai_semantic_api/seed_mysql_secondary.py
```

### C. Start Services
```powershell
# 1. Start Cube Core Container (if not already running)
docker start cube-local

# 2. Start FastAPI Backend
.\ai_semantic_api\.venv\Scripts\python.exe -m uvicorn main:app --app-dir ./ai_semantic_api --host 127.0.0.1 --port 8000

# 3. Start Streamlit Frontend
.\ai_semantic_api\.venv\Scripts\python.exe -m streamlit run frontend/app.py --server.port 8501
```

### D. Execute Test Suite
```powershell
# Run complete test suite (65 tests across all 3 tasks)
.\ai_semantic_api\.venv\Scripts\python.exe -m pytest ai_semantic_api/tests -v -k "not test_integration_live"
```

---

## 7. Mentor-Ready Technical Q&A

### Q1: Why generate Cube semantic models from schemas rather than having an LLM write raw SQL directly against PostgreSQL?
> **Answer**: Direct Text-to-SQL is fragile in enterprise production. LLMs frequently hallucinate column names, fabricate joins, miscalculate complex business formulas (e.g. revenue after discounts), and leak database schemas. By generating **Cube Semantic Models**, we establish a version-controlled, single source of truth for business metrics. The LLM only plans queries using pre-approved measures and dimensions, while Cube compiles the mathematically correct, optimized SQL.

### Q2: Why differentiate "Schema Discovery" from "Semantic Metadata Generation"?
> **Answer**: A physical database schema contains raw technical facts: tables, column data types, nullable flags, and foreign keys. A **semantic model**, however, encodes *business meaning*: which columns represent qualitative dimensions (e.g., categories, departments), which numeric fields should be aggregated as sums or averages, and what business definitions apply. Treating schema discovery as separate from semantic generation ensures that raw facts are strictly verified while metric suggestions follow disciplined business heuristics.

### Q3: Why did you stage models in `staged_models/` before deploying them to `model/cubes/`?
> **Answer**: Cube Core recursively compiles all YAML files inside its schema path (`model/`). If candidate models were generated directly into `model/`, unverified models could cause compilation conflicts or duplicate cube errors. The staging workflow (`staged_models/ -> Validation -> Deployment`) provides a review gateway, syntax verification, and automatic rollback protection.

### Q4: Why did you choose MySQL over MongoDB for the second data source?
> **Answer**: Cube Core v1.8.3 does not natively support the raw MongoDB BSON wire protocol; it requires the MongoDB Connector for BI (`mongosqld`) which translates SQL to MongoDB aggregations. Rather than introducing an unsupported or synthetic connector, we integrated **MySQL 8.2**, which is natively supported by Cube's `@cubejs-backend/mysql-driver`. Furthermore, MySQL 8 supports semi-structured JSON document storage, allowing us to demonstrate both multi-source database connections and NoSQL document querying through Cube's `JSON_EXTRACT` dimensions.

### Q5: How do the two AI providers (Ollama and OpenAI) integrate without duplicating validation code?
> **Answer**: We implemented the **Strategy Pattern** with `BaseAIProvider`. Both `OllamaProvider` and `OpenAIProvider` adhere to the same contract: receiving the natural-language question and catalog prompt, and returning a structured `QueryPlan`. Downstream validation (`QueryValidator`), limit enforcement, security sanitization, and execution against Cube Core are shared in a single pipeline. This allows switching providers with a single environment flag (`AI_PROVIDER`) without altering application logic.

---

## 8. Migration Architecture: PostgreSQL + Ollama to MySQL + OpenAI

### A. Database Migration Summary
- **Source Database:** PostgreSQL `dremio_demo` (`localhost:5432`)
- **Target Database:** MySQL Server 8.0 `Mall_Database` (`localhost:3306`)
- **Migrated Business Tables:** `orders`, `customers`, `products`, `emp`, `regions`, `suppliers`
- **Data Fidelity:** 100% match on row counts, foreign key constraints, and numeric business aggregates (`orders.total_quantity`, `orders.total_orders`, `products.total_price`, `emp.total_salary`, `suppliers.average_rating`).
- **Semantic Layer Update:** Cube Core (`cube.js`) driverFactory reconfigured to strictly target MySQL `Mall_Database` with zero fallback to PostgreSQL. All Cube YAML models updated from `public.<table_name>` to `<table_name>`.

### B. AI Provider Migration Summary
- **Previous AI Providers:** Ollama (`llama3.2:3b`), OpenAI (`gpt-4o-mini`).
- **Active Free Tier AI Provider:** Google Gemini API (`gemini-flash-latest`) using the official `google-genai` Python SDK.
- **Runtime Decoupling:** Ollama and OpenAI runtime dependencies completely removed from FastAPI startup requirements. No silent fallback to paid APIs or offline models.
- **Provider Endpoint:** `/provider` actively reports `ai_provider: "gemini"`.

---

## 9. Task: Integration of Google Gemini Free API Tier

### A. Architecture & SDK
- **Official SDK:** Installed and integrated `google-genai` (v2.31.0) into the backend virtual environment.
- **Provider Implementation:** Implemented `GeminiProvider(BaseAIProvider)` in `ai_semantic_api/providers.py` following the Strategy pattern.
- **Strict Free Tier Model Selection:**
  - Active Model: `gemini-flash-latest` (and `gemini-3.8-flash`), fully available and validated on the Google Gemini Free Tier.
  - Deprecated Model Handling: Identified that legacy models such as `gemini-2.5-flash` return `404 NOT_FOUND` for new API keys, whereas `gemini-flash-latest` provides instant, reliable structured responses.
- **Structured JSON Output:** Utilizes `response_mime_type="application/json"` with `temperature=0.0` for deterministic query planning aligned with Cube Core catalog metadata.

### B. Security & Secret Protection
- **No Hardcoded Keys:** Gemini API key is loaded dynamically from `GEMINI_API_KEY` via `.env` or system environment variables.
- **Zero Secret Exposure:** Strict security measures prevent API keys or credential hashes from being printed in logs, console outputs, or user-facing chat interfaces.
- **`.env.example` Template:** Maintained clean template configuration for reproduction.

### C. Error Handling & Exception Mapping
All Gemini API exceptions from `google.genai.errors` are captured and mapped to appropriate HTTP status codes:
1. **Rate Limits (`ClientError` 429 / `RESOURCE_EXHAUSTED`):**
   Mapped to HTTP `429 Too Many Requests` with a clear retry advisory.
2. **Model Deprecation / Not Found (`ClientError` 404 / `NOT_FOUND`):**
   Mapped to HTTP `502 Bad Gateway` detailing that the model is unavailable on the free tier.
3. **Authentication / Client Errors (`ClientError` 400 / 403 / `API_KEY_INVALID`):**
   Mapped to HTTP `502 Bad Gateway` indicating invalid credentials or request parameters.
4. **Service Unavailability (`ServerError` 503 / `UNAVAILABLE`):**
   Mapped to HTTP `503 Service Unavailable` with temporary outage guidance.
5. **Schema Violations & Non-Analytical Queries:**
   Ambiguous or non-analytical questions (e.g. general chit-chat, bitcoin price queries) are validated against Cube Core metadata and safely rejected with HTTP `422 Unprocessable Entity` or descriptive user guidance.

### D. Verification and Test Results
- **Unit and Mocked Provider Tests:** 67 passed tests verifying schema generation, lifecycle staging, multi-database drivers, query validation, and provider exception mapping.
- **Live Integration Tests:** 4 live end-to-end tests executing through FastAPI against Google Gemini Free API, Cube Core, and MySQL `Mall_Database`:
  1. *Total orders count:* `orders.total_orders` = 5 (`HTTP 200`)
  2. *Top revenue category:* `products.category` = "Electronics", `orders.total_revenue` = 71100.00 (`HTTP 200`)
  3. *Department salary filter:* `emp.department` = "IT", `emp.total_salary` = 70000.00 (`HTTP 200`)
  4. *Out-of-domain rejection:* "bitcoin stock price" rejected safely (`HTTP 422`)
- **Total Test Suite:** **71 passed out of 71 tests (100% pass rate)**.


