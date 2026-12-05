# Float Frontend

This is the frontend for the Float project, a latent-thought based learning agent designed to run on locally managed hardware with a focus on privacy.

## Overview

The React app brings together Chat, conversation history, the Agent Console, and Knowledge. Open the Visualizations tab in Knowledge to explore the graph stored by the backend.

## Project Structure

```
frontend/
│
├── src/
│   ├── components/
│   │   ├── KnowledgeViewer.jsx
│   │   ├── KnowledgeVisualizationsTab.jsx
│   │   ├── HistorySidebar.jsx
│   │   ├── AgentConsole.jsx
│   │   ├── Chat.jsx
│   │   ├── App.jsx
│   ├── utils/
│   │   ├── proxy.js
│   ├── styles/
│   ├── main.jsx
│
├── package.json
├── README.md
```

## Setup Instructions

1. **Install Dependencies**:
   ```bash
   # Run from the repository root; package-lock.json is workspace-owned.
   npm install
   ```
   This installs React, D3, and all other packages required by the UI.

2. **Run the Development Server**:
   ```bash
   npm run dev --workspace frontend
   ```

3. **Build for Production**:
   ```bash
   npm run build --workspace frontend
   ```

### Configuration

The shared proxy helper defaults to `/api` and accepts `VITE_API_BASE_URL` at build time. The development server proxies same-origin API requests to the backend.

For more information, refer to the backend documentation and the main project README.
