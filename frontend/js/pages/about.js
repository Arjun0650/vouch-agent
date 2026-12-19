/* About Agent — product introduction page (static content only). */
import { icon } from '../icons.js';

const capabilities = [
  {
    icon: 'database',
    title: 'Dataset Intelligence',
    items: [
      'Upload CSV datasets.',
      'Inspect uploaded datasets.',
      'View dataset structures and records.',
      'Identify column types.',
    ],
  },
  {
    icon: 'search',
    title: 'Automated Data Profiling',
    items: [
      'Identify missing values.',
      'Detect duplicate records.',
      'Calculate dataset statistics.',
      'Examine data completeness.',
    ],
  },
  {
    icon: 'assistant',
    title: 'Conversational AI',
    items: [
      'Ask questions about uploaded datasets using natural language.',
      'Receive answers grounded in available dataset information.',
      'Ask follow-up questions.',
      'Maintain conversation history.',
    ],
  },
  {
    icon: 'layers',
    title: 'Intelligent Data Processing',
    items: [
      'Use Pandas for structured data analysis.',
      'Process analytical queries.',
      'Support AI-assisted query interpretation and response generation.',
    ],
  },
  {
    icon: 'overview',
    title: 'Workspace Management',
    items: [
      'Manage uploaded datasets.',
      'Switch between available datasets.',
      'Access previous conversations.',
    ],
  },
];

const steps = [
  { n: '01', icon: 'upload', title: 'Upload Data', text: 'Users upload their financial CSV files.' },
  { n: '02', icon: 'code', title: 'Data Processing', text: 'The system reads and processes the uploaded information using Python and Pandas.' },
  { n: '03', icon: 'search', title: 'Data Profiling', text: 'The system examines records, identifies missing values, detects duplicates and understands the dataset structure.' },
  { n: '04', icon: 'spark', title: 'Intelligent Analysis', text: 'The AI-assisted processing system interprets user questions and performs relevant data analysis.' },
  { n: '05', icon: 'check', title: 'Meaningful Answers', text: 'Users receive understandable answers based on the available data.' },
];

const technologies = [
  { icon: 'code', name: 'Python', role: 'Core application logic.' },
  { icon: 'bolt', name: 'FastAPI', role: 'Backend and API framework.' },
  { icon: 'table', name: 'Pandas', role: 'Financial dataset processing and analysis.' },
  { icon: 'database', name: 'SQLite', role: 'Application data persistence.' },
  { icon: 'spark', name: 'Gemini API', role: 'AI-assisted query interpretation and response generation.' },
];

const futureAreas = [
  'Advanced financial intelligence.',
  'Automated invoice and transaction analysis.',
  'Vendor intelligence and spending insights.',
  'An improved long-term agent memory system.',
  'Proactive financial alerts and anomaly detection.',
  'More advanced business decision support.',
  'Deeper integration with the Vouch financial ecosystem.',
];

const principles = [
  { icon: 'database', title: 'Data over assumptions.', text: 'Answers come from the uploaded dataset, not from guesses.' },
  { icon: 'bolt', title: 'Intelligence over manual effort.', text: 'Analysis runs through processing and AI assistance instead of manual spreadsheet work.' },
  { icon: 'target', title: 'Insights over raw numbers.', text: 'The goal is clear, understandable answers that support decisions.' },
];

function cardList(items) {
  return `<ul class="about-list">${items.map((item) => `<li>${icon('check', 13)}<span>${item}</span></li>`).join('')}</ul>`;
}

export function render() {
  const capabilityCards = capabilities.map((card, index) => `
    <article class="about-card about-anim" style="animation-delay:${0.05 * index}s">
      <div class="about-card-icon">${icon(card.icon, 20)}</div>
      <h3>${card.title}</h3>
      ${cardList(card.items)}
    </article>`).join('');

  const workflow = steps.map((step, index) => `
    <div class="about-step about-anim" style="animation-delay:${0.08 * index}s">
      <div class="about-step-icon">${icon(step.icon, 22)}</div>
      <div class="about-step-body">
        <div class="about-step-num">Step ${Number(step.n)}</div>
        <h3>${step.title}</h3>
        <p>${step.text}</p>
      </div>
    </div>`).join('');

  const techCards = technologies.map((tech, index) => `
    <article class="about-tech about-anim" style="animation-delay:${0.05 * index}s">
      <div class="about-card-icon">${icon(tech.icon, 20)}</div>
      <h3>${tech.name}</h3>
      <p>${tech.role}</p>
    </article>`).join('');

  const futureCards = futureAreas.map((area, index) => `
    <div class="about-future-item about-anim" style="animation-delay:${0.05 * index}s">
      <span class="about-future-mark">${icon('spark', 14)}</span>
      <span>${area}</span>
    </div>`).join('');

  const principleCards = principles.map((item, index) => `
    <article class="about-principle about-anim" style="animation-delay:${0.06 * index}s">
      <div class="about-card-icon">${icon(item.icon, 20)}</div>
      <h3>${item.title}</h3>
      <p>${item.text}</p>
    </article>`).join('');

  return `
  <div class="about-page" id="about-page">
    <div class="about-inner">
      <div class="about-back-row">
        <button class="btn btn-ghost" id="about-back">${icon('chevronLeft', 15)} Back to Dashboard</button>
      </div>

      <section class="about-hero about-anim">
        <div class="about-hero-orb" aria-hidden="true"></div>
        <div class="about-eyebrow">${icon('spark', 13)} About Vouch AI</div>
        <h1>Meet <em>Vouch AI Agent</em></h1>
        <p class="about-hero-sub">Your Intelligent Financial Business Copilot.</p>
        <p class="about-hero-text">Vouch AI is an intelligent financial data assistant designed to help businesses understand their financial information through natural-language conversations, automated data analysis and meaningful insights.</p>
        <p class="about-hero-text">Instead of manually searching through spreadsheets and financial records, users can interact with their data using simple questions and receive relevant, data-grounded answers.</p>
        <div class="about-hero-actions">
          <button class="btn btn-primary btn-lg" id="about-explore">${icon('layers', 16)} Explore Capabilities</button>
          <button class="btn btn-lg about-btn-glow" id="about-workspace">${icon('assistant', 16)} Open AI Workspace</button>
        </div>
      </section>

      <section class="about-section" id="about-intro">
        <div class="about-kicker">Overview</div>
        <h2 class="about-title">What Is Vouch AI?</h2>
        <p class="about-lead">Vouch AI aims to simplify financial data analysis by combining conversational artificial intelligence with structured financial data processing.</p>
        <p class="about-lead">The goal is to make financial information easier to access, understand and interpret without requiring users to have advanced technical or analytical knowledge.</p>
      </section>

      <section class="about-section" id="about-capabilities">
        <div class="about-kicker">Capabilities</div>
        <h2 class="about-title">What Can It Do Today?</h2>
        <p class="about-lead">These features are available in Vouch AI now.</p>
        <div class="about-grid about-grid-cards">${capabilityCards}</div>
      </section>

      <section class="about-section" id="about-workflow">
        <div class="about-kicker">Workflow</div>
        <h2 class="about-title">How Does It Work?</h2>
        <p class="about-lead">From a CSV file to a clear answer in five steps.</p>
        <div class="about-steps">${workflow}</div>
      </section>

      <section class="about-section" id="about-tech">
        <div class="about-kicker">Technology</div>
        <h2 class="about-title">Technology Behind Vouch AI</h2>
        <div class="about-grid about-grid-tech">${techCards}</div>
      </section>

      <section class="about-section about-future" id="about-future">
        <div class="about-future-head">
          <div>
            <div class="about-kicker">Future Vision</div>
            <h2 class="about-title">Where Intelligence Meets Financial Management</h2>
          </div>
          <span class="badge cyan">Future development areas · Planned</span>
        </div>
        <p class="about-lead">Vouch AI is evolving toward deeper, proactive financial intelligence. The areas below are planned capabilities. They are not available today.</p>
        <div class="about-future-grid">${futureCards}</div>
      </section>

      <section class="about-section" id="about-philosophy">
        <div class="about-kicker">Philosophy</div>
        <h2 class="about-title">Not Just Another Chatbot.</h2>
        <p class="about-lead">Vouch AI is designed to go beyond generic question-answering. Its long-term objective is to understand business financial data, perform meaningful analysis and help users make informed decisions.</p>
        <div class="about-grid about-grid-3">${principleCards}</div>
      </section>

      <div class="about-footer about-anim">
        <button class="btn btn-primary" id="about-footer-workspace">${icon('assistant', 15)} Open AI Workspace</button>
        <button class="btn" id="about-footer-back">${icon('overview', 15)} Back to Dashboard</button>
      </div>
    </div>
  </div>`;
}

export function mount(ctx) {
  const scrollToCapabilities = () => {
    document.getElementById('about-capabilities')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  };
  document.getElementById('about-explore')?.addEventListener('click', scrollToCapabilities);
  document.getElementById('about-workspace')?.addEventListener('click', () => ctx.navigate('assistant'));
  document.getElementById('about-footer-workspace')?.addEventListener('click', () => ctx.navigate('assistant'));
  document.getElementById('about-back')?.addEventListener('click', () => ctx.navigate('dashboard'));
  document.getElementById('about-footer-back')?.addEventListener('click', () => ctx.navigate('dashboard'));
}
