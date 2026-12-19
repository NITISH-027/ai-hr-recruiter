/* Demo data. Shapes mirror the backend contract documented in README.md.
   Every screen in demo mode is built from this file. */
window.FIXTURES = {
  org: { reviewer: "Priya", first_name: "Priya", email: "priya@northwind.io" },
  role: { title: "Senior Backend Engineer", rubric: "1.4.2" },

  today: {
    waiting: 3,
    blocked: 2,
    drafts: 1,
    above_the_line: 3,
    sparkline: [8, 11, 9, 14, 13, 18, 17, 22, 21, 26, 31],
    blocked_track: { filled: 2, total: 5 },
    drafts_track: { filled: 1, total: 3 }
  },

  candidates: [
    {
      id: "sara-iyer",
      name: "Sara Iyer",
      score: 48,
      headline: "Strong backend experience, but no documented evidence of cloud infrastructure expertise.",
      status: "waiting",
      blocked: true,
      document: "sara-iyer-resume.pdf",
      criteria: [
        { key: "technical", name: "Technical Experience", weight: 0.3, score: 72, page: 1,
          quote: "Built and deployed scalable backend services using Python and FastAPI." },
        { key: "system-design", name: "System Design", weight: 0.3, score: 58, page: 2,
          quote: "Designed REST APIs and integrated PostgreSQL databases for production applications." },
        { key: "leadership", name: "Leadership", weight: 0.2, score: 35, page: 2,
          quote: "Collaborated with cross-functional teams to deliver projects within deadlines." },
        { key: "cloud", name: "Cloud Infrastructure", weight: 0.2, score: 0, page: 3,
          quote: null, gap: true,
          gap_note: "A gap, not a low score. Nothing in the document supports this must-have." }
      ]
    },
    {
      id: "arjun-menon",
      name: "Arjun Menon",
      score: 76,
      headline: "Meets the technical requirements, with limited evidence of leading cross-functional initiatives.",
      status: "waiting",
      blocked: false,
      document: "arjun-menon-resume.pdf",
      criteria: [
        { key: "technical", name: "Technical Experience", weight: 0.3, score: 88, page: 1,
          quote: "Owned the payments ledger service from design to on-call, covering 14 services and about 900 requests per second at peak." },
        { key: "system-design", name: "System Design", weight: 0.3, score: 81, page: 2,
          quote: "Led the migration from a single Postgres instance to a sharded setup with zero downtime over four months." },
        { key: "leadership", name: "Leadership", weight: 0.2, score: 46, page: 3,
          quote: "Reviewed design documents for two neighbouring teams and mentored three engineers through their first on-call rotation." },
        { key: "cloud", name: "Cloud Infrastructure", weight: 0.2, score: 74, page: 2,
          quote: "Provisioned the staging environment in Terraform and ran the cost review that cut the monthly bill by 31 percent." }
      ]
    },
    {
      id: "ananya-rao",
      name: "Ananya Rao",
      score: 63,
      headline: "Relevant product experience, but a mandatory qualification remains unverified.",
      status: "waiting",
      blocked: true,
      document: "ananya-rao-resume.pdf",
      criteria: [
        { key: "technical", name: "Technical Experience", weight: 0.3, score: 71, page: 1,
          quote: "Shipped the billing and entitlements layer for a B2B product used by 240 paying teams." },
        { key: "system-design", name: "System Design", weight: 0.3, score: 64, page: 2,
          quote: "Designed an idempotent webhook pipeline that replays failed deliveries for seven days." },
        { key: "leadership", name: "Leadership", weight: 0.2, score: 58, page: 2,
          quote: "Ran the weekly product review with design and support for eight months." },
        { key: "cloud", name: "Cloud Infrastructure", weight: 0.2, score: 22, page: 3,
          quote: "Deployed services through the platform team's pipeline; no direct ownership of cloud infrastructure described." }
      ],
      gaps: [
        { name: "Mandatory qualification", note: "A gap, not a low score. The posting requires a current security clearance; the document does not mention one." }
      ]
    }
  ],

  drafts: {
    "sara-iyer": {
      id: "draft-sara-iyer",
      candidate_id: "sara-iyer",
      to_name: "Sara Iyer",
      to_email: "sara.iyer@example.com",
      subject: "Next steps in your application",
      body: [
        "Hi Sara,",
        "Thank you for taking the time to share your experience with us.",
        "We've reviewed your application and would like to understand a little more about your experience with cloud infrastructure, particularly your work with production deployments.",
        "Could you share any additional details or examples that might help us complete the evaluation?",
        "Looking forward to hearing from you.",
        "Best regards,\nPriya"
      ],
      sender: "priya@northwind.io",
      hash: null
    }
  }
};
