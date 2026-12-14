// Loaded by the DSH client module loader. Reuse the host's React and sidebar.
window.__ModuleLoader__.load({
  id: 'dsh-readpetal',
  factory(require) {
    const { createElement: h, useState } = require('react')
    const id = 'readpetal'
    function Icon({ size }) {
      return h('svg', {
        width: size, height: size, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor',
        strokeWidth: 1.7, strokeLinecap: 'round', strokeLinejoin: 'round', 'aria-hidden': true,
      }, h('path', { d: 'M12 20C5 19 2 16 2 9c5 1 9 4 10 11Zm0 0c7-1 10-4 10-11-5 1-9 4-10 11ZM8.5 9C9 6 10 4 12 2c2 2 3 4 3.5 7' }))
    }
    function Reader() {
      const [attempt, retry] = useState(0)
      const [state, setState] = useState('loading')
      const errors = {
        runtime: '未找到兼容的排版引擎。请确认使用的是 Mac 版 DSH 0.3，并检查桌面版是否安装完整。',
        dependencies: '排版组件安装失败。请检查网络能否访问 GitHub 和 PyPI，并确认磁盘空间充足后重试。',
        error: 'ReadPetal 暂时无法启动。请重新加载，若仍失败请检查插件安装状态。',
      }
      return h('section', {
        'aria-label': 'ReadPetal',
        style: { height: '100%', width: '100%', minWidth: 0, minHeight: 0, flex: 1, display: 'grid', gridTemplateRows: 'minmax(0, 1fr)' },
      },
      errors[state] ? h('div', { style: { placeSelf: 'center', textAlign: 'center', padding: 24, lineHeight: 1.7, maxWidth: '32em' } },
        h('p', { role: 'alert' }, errors[state]),
        h('button', { type: 'button', style: { minHeight: 44, padding: '0 20px', cursor: 'pointer', border: '1px solid currentColor', borderRadius: 8 },
          onClick() { retry(attempt + 1); setState('loading') } }, '重新加载')) :
        h('iframe', {
          key: attempt, title: 'ReadPetal 论文工作台', src: '/readpetal/',
          style: { border: 0, height: '100%', width: '100%', gridArea: '1 / 1', minHeight: 0 },
          onLoad(event) {
            try {
              const doc = event.currentTarget.contentDocument
              const reason = doc?.body?.dataset.paperflowError
              setState(doc?.getElementById('download') ? 'ready' :
                Object.hasOwn(errors, reason) ? reason : 'error')
            } catch { setState('error') }
          },
        }),
      state === 'loading' && h('span', { role: 'status', 'aria-live': 'polite',
        style: { gridArea: '1 / 1', placeSelf: 'center', zIndex: 1, padding: 24, textAlign: 'center', lineHeight: 1.7 } },
        '正在打开 ReadPetal…', h('br'), '首次使用会从 GitHub 和 PyPI 下载排版组件，请保持联网。'))
    }
    return {
      inject: ['slots', 'locale'],
      apply(ctx) {
        ctx.effect(() => ctx.locale.register(id, { en: { title: 'ReadPetal' }, zh: { title: 'ReadPetal' } }))
        const t = ctx.locale.bind(id)
        ctx.inject(['layout'], ({ slots }) => {
          const main = slots.inject('main', () => slots.register({ name: 'main', key: id, locale: id }, Reader))
          const sidebar = slots.inject('sidebar.panellist', () => slots.register({
            name: 'sidebar.panellist', id, order: 45, label: () => t('title'), locale: id,
          }, Icon))
          return () => { sidebar(); main() }
        })
      },
    }
  },
})
