"""The vocabulary the job-description reader knows.

Two tables: skills (what a hiring manager asks for) and domains (the problem
space the role sits in). Kept as data, not prose, so the parser stays a parser
and the same row drives the rubric signals, the posting requirements and the
platform choice.

Each skill is (key, label, category, signals). Signals are the words a JD
actually uses; they become the extraction signals on the generated criterion.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Skill:
    key: str
    label: str
    category: str
    signals: tuple[str, ...]


SKILLS: tuple[Skill, ...] = (
    # languages and data
    Skill("python", "Python", "language", ("python",)),
    Skill("java", "Java", "language", ("java",)),
    Skill("javascript", "JavaScript", "language", ("javascript", "js")),
    Skill("typescript", "TypeScript", "language", ("typescript",)),
    Skill("go", "Go", "language", ("golang", "go lang")),
    Skill("rust", "Rust", "language", ("rust",)),
    Skill("cpp", "C++", "language", ("c++",)),
    Skill("csharp", "C#", "language", ("c#", ".net")),
    Skill("php", "PHP", "language", ("php", "laravel")),
    Skill("ruby", "Ruby", "language", ("ruby", "rails")),
    Skill("kotlin", "Kotlin", "language", ("kotlin",)),
    Skill("swift", "Swift", "language", ("swift",)),
    Skill("scala", "Scala", "language", ("scala",)),
    Skill("sql", "SQL", "data", ("sql",)),
    # frontend
    Skill("react", "React", "frontend", ("react", "react.js", "reactjs")),
    Skill("nextjs", "Next.js", "frontend", ("next.js", "nextjs")),
    Skill("vue", "Vue", "frontend", ("vue", "vue.js", "nuxt")),
    Skill("angular", "Angular", "frontend", ("angular",)),
    Skill("html", "HTML and CSS", "frontend", ("html", "css", "tailwind")),
    # backend and platform
    Skill("node", "Node.js", "backend", ("node.js", "nodejs", "node")),
    Skill("django", "Django", "backend", ("django",)),
    Skill("flask", "Flask", "backend", ("flask",)),
    Skill("fastapi", "FastAPI", "backend", ("fastapi",)),
    Skill("spring", "Spring", "backend", ("spring boot", "spring")),
    Skill("rest", "REST APIs", "backend", ("rest", "restful", "api", "apis", "endpoint", "api design")),
    Skill("graphql", "GraphQL", "backend", ("graphql",)),
    Skill("microservices", "Microservices", "backend", ("microservice", "microservices")),
    Skill("systemdesign", "System design", "practice", ("system design", "distributed system", "scalab")),
    # data stores and pipelines
    Skill("postgres", "PostgreSQL", "data", ("postgres", "postgresql")),
    Skill("mysql", "MySQL", "data", ("mysql",)),
    Skill("mongodb", "MongoDB", "data", ("mongodb", "mongo")),
    Skill("redis", "Redis", "data", ("redis",)),
    Skill("kafka", "Kafka", "data", ("kafka", "rabbitmq", "pub/sub")),
    Skill("elasticsearch", "Elasticsearch", "data", ("elasticsearch", "opensearch")),
    Skill("warehouse", "Data warehouse", "data", ("snowflake", "bigquery", "redshift")),
    Skill("spark", "Spark", "data", ("spark", "pyspark")),
    Skill("airflow", "Orchestration", "data", ("airflow", "dbt", "dagster")),
    Skill("pandas", "Pandas", "data", ("pandas", "numpy")),
    Skill("etl", "Data pipelines", "data", ("etl", "elt", "data pipeline", "data pipelines", "data warehouse")),
    # machine learning
    Skill("ml", "Machine learning", "ml", ("machine learning", "ml models", "modelling")),
    Skill("deeplearning", "Deep learning", "ml", ("deep learning", "neural network")),
    Skill("pytorch", "PyTorch", "ml", ("pytorch", "tensorflow")),
    Skill("nlp", "NLP", "ml", ("nlp", "natural language")),
    Skill("llm", "LLMs", "ml", ("llm", "large language model", "generative ai", "genai", "rag")),
    Skill("mlops", "MLOps", "ml", ("mlops", "model deployment", "model monitoring")),
    # cloud and operations
    Skill("aws", "AWS", "cloud", ("aws", "amazon web services")),
    Skill("gcp", "GCP", "cloud", ("gcp", "google cloud")),
    Skill("azure", "Azure", "cloud", ("azure",)),
    Skill("docker", "Docker", "cloud", ("docker", "container")),
    Skill("kubernetes", "Kubernetes", "cloud", ("kubernetes", "k8s", "eks", "gke")),
    Skill("terraform", "Terraform", "cloud", ("terraform", "infrastructure as code", "iac")),
    Skill("cicd", "CI/CD", "cloud", ("ci/cd", "cicd", "continuous integration", "github actions", "jenkins")),
    Skill("linux", "Linux", "cloud", ("linux", "unix", "shell")),
    Skill("observability", "Observability", "cloud", ("observability", "monitoring", "prometheus", "grafana", "datadog")),
    Skill("oncall", "Production operations", "practice", ("on-call", "on call", "incident", "sre", "production support")),
    # engineering practice
    Skill("testing", "Testing", "practice", ("unit test", "testing", "pytest", "jest", "test coverage", "automated test")),
    Skill("codereview", "Code review", "practice", ("code review", "pull request", "peer review")),
    Skill("security", "Application security", "practice", ("security", "owasp", "authentication", "authorisation", "authorization")),
    Skill("performance", "Performance", "practice", ("performance", "latency", "throughput", "optimis", "optimiz")),
    Skill("documentation", "Written communication", "practice", ("documentation", "design doc", "rfc", "technical writing", "write")),
    Skill("agile", "Agile delivery", "practice", ("agile", "scrum", "sprint", "kanban")),
    # product, business, operations
    Skill("product", "Product thinking", "business", ("product management", "product thinking", "roadmap", "product owner")),
    Skill("analytics", "Analytics", "business", ("analytics", "a/b test", "ab test", "experimentation")),
    Skill("excel", "Excel", "business", ("excel", "spreadsheet", "google sheets")),
    Skill("bi", "BI and dashboards", "business", ("tableau", "power bi", "looker", "dashboard")),
    Skill("figma", "Figma", "business", ("figma", "sketch", "wireframe", "prototyp")),
    Skill("salesforce", "Salesforce", "business", ("salesforce", "hubspot", "crm")),
    Skill("seo", "SEO", "business", ("seo", "search engine optimi", "sem")),
    Skill("content", "Content writing", "business", ("content writing", "copywriting", "content marketing")),
    Skill("accounting", "Accounting", "business", ("accounting", "bookkeeping", "tally", "gst", "reconciliation")),
    Skill("payroll", "Payroll", "business", ("payroll", "statutory", "provident fund")),
    Skill("recruiting", "Recruiting", "business", ("recruit", "sourcing", "talent acquisition", "hiring pipeline")),
    Skill("stakeholder", "Stakeholder management", "business", ("stakeholder", "cross-functional", "cross functional")),
    Skill("communication", "Communication", "business", ("communication", "presentation", "client facing", "client-facing")),
    Skill("support", "Customer support", "business", ("customer support", "customer service", "zendesk", "freshdesk")),
    Skill("sales", "Sales", "business", ("inside sales", "telesales", "business development", "quota", "lead generation")),
    Skill("ops", "Operations", "business", ("operations", "supply chain", "logistics", "fulfilment", "fulfillment")),
)

SKILL_BY_KEY = {skill.key: skill for skill in SKILLS}

DOMAINS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("payments", "Payments", ("payments", "payment", "billing", "ledger", "settlement", "upi", "fintech")),
    ("banking", "Banking", ("banking", "lending", "loans", "credit", "nbfc", "insurance")),
    ("ecommerce", "E-commerce", ("ecommerce", "e-commerce", "marketplace", "retail", "quick commerce", "d2c")),
    ("healthcare", "Healthcare", ("healthcare", "health tech", "healthtech", "clinical", "hospital", "patient")),
    ("edtech", "Education", ("edtech", "education", "learning platform", "students", "school")),
    ("logistics", "Logistics", ("logistics", "fleet", "delivery network", "warehouse", "shipping")),
    ("saas", "SaaS", ("saas", "b2b software", "enterprise software")),
    ("gaming", "Gaming", ("gaming", "games", "game studio", "unity")),
    ("media", "Media", ("media", "streaming", "publishing", "news", "content platform")),
    ("travel", "Travel", ("travel", "hospitality", "hotel", "booking engine")),
    ("manufacturing", "Manufacturing", ("manufacturing", "factory", "plant", "industrial")),
    ("agritech", "Agriculture", ("agritech", "agriculture", "farming", "farmer")),
    ("hrtech", "HR technology", ("hr tech", "hrtech", "people platform", "payroll platform")),
)

CITIES: tuple[str, ...] = (
    "bengaluru", "bangalore", "mumbai", "pune", "hyderabad", "chennai", "delhi", "new delhi",
    "gurugram", "gurgaon", "noida", "kolkata", "ahmedabad", "jaipur", "kochi", "cochin",
    "trivandrum", "thiruvananthapuram", "indore", "coimbatore", "chandigarh", "mysuru",
    "mysore", "nagpur", "surat", "vadodara", "bhubaneswar", "lucknow", "goa",
    "london", "berlin", "dubai", "singapore", "new york", "san francisco", "toronto",
)

INDIA_CITIES = frozenset(CITIES[:28])

# Words that carry no meaning on their own. The posting generator uses this list
# to decide whether a generated sentence is supported by the job description.
STOPWORDS = frozenset(
    """a an the and or but if then than that this these those we you your our us they their it its
    is are was were be been being will would can could should may might must do does did done have has
    had not no with for from to of in on at by as into about across over under more most other such
    who whom which what when where why how all any both each few many some own same so too very
    role team work working job position candidate candidates apply application please strong good
    great excellent ability able experience experienced years year plus etc also using use used
    """.split()
)
