import { createLogger, defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'

const commonTestExcludes = [
  'stress/**',
  '**/node_modules/**',
  '**/dist/**',
  '**/cypress/**',
  '**/.{idea,git,cache,output,temp}/**',
  '**/{karma,rollup,webpack,vite,vitest,jest,ava,babel,nyc,cypress,tsup,build}.config.*',
]

// These .test.ts files exercise browser APIs or React hooks. All remaining
// .test.ts files are pure logic and run in the faster Node project.
const browserTestFiles = [
  'src/api/core.test.ts',
  'src/components/useJobListLoadMore.test.ts',
  'src/components/packages/packageHistoryReload.test.ts',
  // dockPlacement.ts 的 load/save 触碰 window.localStorage（纯几何函数本身
  // node-safe，但守卫按「源文件引用 DOM 全局」整文件判定，注册进 jsdom）。
  'src/features/agentPanelDock/dockPlacement.test.ts',
  // previewDisplayMode.ts 同样触碰 window.localStorage（#528）。
  'src/features/previewPanel/previewDisplayMode.test.ts',
  // panelCsp.ts 用 DOMParser/document 注入 CSP 与盖 nonce（#989）。
  'src/features/previewPanel/panelCsp.test.ts',
  'src/features/previewPanel/panelCspBundleNonce.test.ts',
  'src/hooks/useDashboardEvents.test.ts',
  'src/hooks/useDebouncedCallback.test.ts',
  'src/hooks/useWorkspaceEvents.test.ts',
  'src/lib/download.test.ts',
  'src/lib/htmlText.test.ts',
  'src/lib/latex.test.ts',
  'src/lib/sanitizeHtml.test.ts',
  'src/hooks/useJobFilterRefetch.test.ts',
  'src/pages/jobDetail/usePackageAction.test.ts',
  'src/pages/jobDetail/useUpgradeWorkflowAction.test.ts',
  'src/features/workflowStudio/shared/useWorkflowStudio.test.ts',
  // useWorkflowStudioPageView 本轮起经 useStudioNarrowViewport 触碰
  // window.matchMedia（#797 codex 复审轮的窄屏组合出口）。
  'src/features/workflowStudio/shared/useWorkflowStudioPageView.test.ts',
  'src/features/workflowStudio/shared/useWorkflowStudio.draft.test.ts',
  'src/features/workflowStudio/shared/useWorkflowStudio.draftBaselineSync.test.ts',
  // #1226 四轮 P1：发布删草稿行的前端收尾回归（renderHook 需要 jsdom）。
  'src/features/workflowStudio/shared/useWorkflowStudio.publishReset.test.ts',
  'src/features/workflowStudio/shared/useWorkflowDraftPersistence.test.ts',
  'src/features/workflowStudio/shared/useWorkflowDraftPersistence.cas.test.ts',
  // #809：cas 测试文件超 800 行纪律线拆出的姊妹文件，同走 jsdom 项目。
  'src/features/workflowStudio/shared/useWorkflowDraftPersistence.cas.conflict.test.ts',
  'src/features/workflowStudio/shared/useWorkflowDraftPersistence.cas.resolve.test.ts',
  // #1177：savedHash/空白 skip 主题姊妹文件（同超 1000 行硬上限纪律拆出）。
  'src/features/workflowStudio/shared/useWorkflowDraftPersistence.draftHash.test.ts',
  // #1177 codex R5：flushNow/卸载护栏主题姊妹文件（存量超 800 随触碰拆分）。
  'src/features/workflowStudio/shared/useWorkflowDraftPersistence.flush.test.ts',
  'src/features/workflowStudio/shared/useWorkflowStudioActions.test.ts',
  'src/features/workflowStudio/chat/studioAgentActionRequests.test.ts',
  'src/features/workflowStudio/chat/studioActionInvalidation.test.ts',
  'src/stores/agentsStore.test.ts',
  // approvalActions.test.ts 经 testing/fixtures 链到 agentsStore 的 DOM 全局。
  'src/stores/job/actions/approvalActions.test.ts',
]

// Dev-server proxy noise filter: when the browser reloads / HMR restarts, the
// proxy may still have frames in flight for a WebSocket the client already
// closed, and vite dumps a full "ws proxy error" stack trace for what is a
// benign disconnect (the client reconnects automatically). Collapse those to
// a one-line warning and keep every other error untouched.
const logger = createLogger()
const loggerError = logger.error
logger.error = (msg, options) => {
  const code = (options?.error as NodeJS.ErrnoException | undefined)?.code
  if (
    msg.includes('ws proxy error') &&
    (code === 'ERR_STREAM_WRITE_AFTER_END' || code === 'ECONNRESET')
  ) {
    logger.warn(`ws proxy: client disconnected (${code})`, { timestamp: true })
    return
  }
  loggerError(msg, options)
}

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  const apiTarget = env.VITE_API_TARGET || 'http://127.0.0.1:8000'

  return {
    plugins: [react()],
    customLogger: logger,
    // #989：构建产物的 <script>/<style> 与 <meta property="csp-nonce"> 带此
    // 占位符；Host 的 SPA 路由按响应替换为 per-response nonce（与
    // server/app/http_csp_nonce.py 的 CSP_NONCE_PLACEHOLDER、previewPanel/panelCsp.ts
    // 同值）。vite dev/preview 不替换、也不下发 CSP，占位符无害。
    html: { cspNonce: '__AGENT_LEGION_CSP_NONCE__' },
    css: {
      modules: {
        localsConvention: 'dashes',
      },
    },
    server: {
      proxy: {
        '/api': {
          target: apiTarget,
          // changeOrigin is required so the backend sees the Host header it expects
          // (some ASGI/WebSocket paths rely on this in dev)
          changeOrigin: true,
          ws: true,
        },
      },
    },
    build: {
      rollupOptions: {
        output: {
          manualChunks(id) {
            if (!id.includes('node_modules')) {
              return
            }
            // Split heavy route-scoped deps so they load only with the lazy
            // pages that import them (JobDetail / WorkflowStudio).
            if (id.includes('@mui') || id.includes('@emotion')) {
              return 'vendor-mui'
            }
            if (id.includes('@xyflow') || id.includes('dagre')) {
              return 'vendor-xyflow'
            }
            // Keep eager katex.min.css (imported in main.tsx) out of the
            // katex JS chunk, otherwise the entry preloads all of katex.
            if (id.includes('katex') && !id.endsWith('.css')) {
              return 'vendor-katex'
            }
            if (
              /node_modules\/(react|react-dom|react-router|react-router-dom|scheduler|@remix-run)\//.test(
                id
              )
            ) {
              return 'vendor-react'
            }
            // Markdown rendering (studio chat) and the JSON artifact viewer
            // are heavy and used by few routes — keep them out of the catch-all
            // vendor bucket, which the entry loads on first paint.
            if (id.includes('marked')) {
              return 'vendor-marked'
            }
            if (id.includes('react18-json-view')) {
              return 'vendor-json-view'
            }
            if (id.includes('uplot')) {
              return 'vendor-uplot'
            }
            if (id.includes('dompurify')) {
              return 'vendor-dompurify'
            }
            return 'vendor'
          },
        },
      },
    },
    test: {
      globals: true,
      exclude: commonTestExcludes,
      projects: [
        {
          extends: true,
          test: {
            name: 'logic',
            environment: 'node',
            include: ['src/**/*.test.ts'],
            exclude: [...commonTestExcludes, ...browserTestFiles],
            setupFiles: ['./src/test-setup-node.ts'],
          },
        },
        {
          extends: true,
          test: {
            name: 'component',
            environment: 'jsdom',
            include: ['src/**/*.test.tsx', ...browserTestFiles],
            exclude: commonTestExcludes,
            setupFiles: ['./src/test-setup.ts'],
            // Project-level timeout policy (FLAKY-002 root cause): jsdom
            // rendering is CPU-bound, and under parallel runner load the
            // default 5s per-test timeout fires in batches on tests that pass
            // in isolation. 20s matches the per-test override the historical
            // offender carried; heavy renders get the slack they need while
            // genuine hangs still fail bounded.
            testTimeout: 20_000,
          },
        },
      ],
      coverage: {
        provider: 'v8',
        include: ['src/**/*.{ts,tsx}'],
        reporter: ['text', 'json', 'html'],
        reportsDirectory: './coverage',
        reportOnFailure: true,
        thresholds: {
          lines: 86,
          functions: 80,
          branches: 72,
          statements: 82,
        },
        exclude: [
          'node_modules/',
          'src/**/*.d.ts',
          'src/generated/**',
          'src/testing/**',
          'src/test-setup*.ts',
          'src/**/*.test.ts',
          'src/**/*.test.tsx',
        ],
      },
    },
  }
})
