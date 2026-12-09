/* FileTree 组件：递归文件树 + RAG 搜索下拉框 + 展开/折叠 */
const { ref, reactive, computed, watch, provide, inject, onBeforeUnmount, nextTick } = Vue
import { ICONS } from '../utils/icons.js'
import { initMenuNav } from '../utils/menuNav.js'
import { docHash } from '../utils/vaultLinks.js'
import { showToast } from '../utils/toast.js'
import { api } from '../api.js'
import { createSearchController, shapeSegments, countRows } from '../utils/search.js'
import { isPrivacyScoped, isPrivacyDirHit } from '../utils/privacy.js'
import { isMachineZone, isMachineZoneRoot } from '../utils/machineZone.js'
import { confirmMoveDoc, confirmDeleteDoc } from '../utils/docActions.js'
import { useSkeletonGate } from '../utils/skel.js'

const SEARCH_TOP_K = 8

// 展示排序 collator：locale 感知（中文浏览器 = 拼音序）、numeric 自然序（doc2 < doc10）、
// sensitivity:base 忽略大小写；undefined locale = 用户浏览器 locale
const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' })

// ── 机器区 index/ 回显（display-only + 写抑制；词表对齐服务端 MachineZoneGate）──
// 虚拟根级节点：不在 props.dirs（后端枚举面已排除 index/），代码内固定注入；
// 数据 lazy——首次展开才 fetch，结果页内缓存（模块级 = 整页一次；index/ 是机器
// 生成区，会话内刷新不单独建失效通道）。失败节点仍在：files=[] + error 旗标
// 驱动空态 hint 行，不崩树（静默失败不白屏口径）。
const INDEX_ROOT = 'index'
const indexState = reactive({ files: null, loading: false, error: false })
async function ensureIndexFiles() {
  if (indexState.files !== null || indexState.loading) return  // 已缓存/在途：幂等
  indexState.loading = true
  try {
    const data = await api.getIndexFiles()
    indexState.files = (data && Array.isArray(data.files)) ? data.files : []
    indexState.error = false
  } catch (e) {
    indexState.files = []  // 后端未起/404：空清单 + 错误 hint（节点保留可折叠）
    indexState.error = true
  } finally {
    indexState.loading = false
  }
}

// 递归统计目录总文件数（含所有子目录），用于目录行徽标与文件页头部计数
export function countFiles(node) {
  let total = node.files.length
  for (const child of Object.values(node.dirs)) total += countFiles(child)
  return total
}

// 递归子组件：渲染树节点
const TreeNode = {
  name: 'TreeNode',
  props: {
    node: Object,       // { dirs: {}, files: [] }
    dirPath: { type: String, default: '' },
    currentPath: { type: String, default: null }
  },
  emits: ['select', 'toggle'],
  directives: { 'focus-select': { mounted(el) { el.focus({ preventScroll: true }); el.select() } } },
  setup(props, { emit }) {
    const treeOps = inject('treeOps')
    const treeState = inject('treeState')
    const appState = inject('state')
    const ICONS_LOCAL = ICONS
    // 隐私回显（spec 2026-11-18 §2.5，display-only）：名单命中的目录行 = 锁 glyph + 弱色调
    //（折叠态锁随行本体常驻可见）；其下文件与子目录仅继承弱色调，不逐行挂锁。
    function isPriv(p) { return !!appState && isPrivacyScoped(appState.privacyDirs, p) }
    function isPrivHit(p) { return !!appState && isPrivacyDirHit(appState.privacyDirs, p) }
    // 机器区回显（只读语义，与隐私区分——tooltip 文案不同）：弱色调循 .tree-priv 既有
    // 类复用（最小新增）；锁 glyph 只挂机器区根行本体（isMachineZoneRoot），子级仅继承色调。
    function isMachine(p) { return isMachineZone(p) }
    function isMachineRoot(p) { return isMachineZoneRoot(p) }
    // 从 FileTree 父组件注入展开状态

    function isExpanded(dirPath) {
      const dirs = treeState.expandedDirs.value || treeState.expandedDirs
      return dirs.has(dirPath)
    }

    // 子目录路径：根层 dirPath 为空串，直接拼会多出前导 /（后端 _safe_rel_path 拒绝）
    function childPath(name) {
      return (props.dirPath ? props.dirPath + '/' : '') + name
    }

    // 目录行键盘激活（P1-8）：div[role=button] 上 Enter/Space 均手动（无原生 click）
    function onDirKeydown(e, path) {
      if (treeOps.isEditing(path)) return // 行内改名中：行级激活让位（bug 4a2249fc 同族）
      if (e.key === 'Enter') { e.preventDefault(); emit('toggle', path); return }
      if (e.key === ' ' || e.key === 'Spacebar') { e.preventDefault(); emit('toggle', path) }
    }

    return { treeOps, treeState, ICONS_LOCAL, isExpanded, childPath, onDirKeydown, docHash, isPriv, isPrivHit, isMachine, isMachineRoot }
  },
  template: `
    <div>
      <!-- 子目录新建输入 = 第一子行（与根输入同语义）：本目录内新建文件/文件夹的输入框，
           插入该目录子流首位；rename 模式仍走行内输入（见下方 mode 守卫） -->
      <div v-if="treeOps.editing && treeOps.editing.path === dirPath && treeOps.editing.mode !== 'rename'"
        class="flex items-center gap-1.5 px-2 py-1.5 rounded-lg">
        <span v-if="treeOps.editing.mode === 'new-folder'" class="w-4 inline-flex" v-html="ICONS_LOCAL.folder"></span>
        <input id="child-new-input" type="text"
          class="tree-edit w-full px-1 py-0.5 text-sm border border-border rounded outline-none"
          v-model="treeOps.editing.name" @keydown="treeOps.onEditKeydown($event)"
          @compositionstart="treeOps.composing = true" @compositionend="treeOps.composing = false"
          @blur="treeOps.confirmEdit()">
      </div>
      <!-- 子目录 -->
      <template v-for="(child, name) in node.dirs" :key="name">
        <div class="tree-group group" :class="{ open: isExpanded(childPath(name)) }">
          <div class="tree-row w-full flex items-center gap-1.5 px-2 py-1.5 rounded-lg text-left cursor-pointer"
            :data-dir="childPath(name)"
            :class="{ 'tree-drop-target': treeOps.dropTarget === childPath(name), 'tree-priv': isPriv(childPath(name)) || isMachine(childPath(name)) }"
            role="button" tabindex="0"
            :aria-expanded="isExpanded(childPath(name)) ? 'true' : 'false'"
            @click="treeOps.isEditing(childPath(name)) || $emit('toggle', childPath(name))"
            @keydown="onDirKeydown($event, childPath(name))"
            @contextmenu.prevent="treeOps.openMenu($event, childPath(name), true)"
            :draggable="!isMachine(childPath(name))"
            @dragstart="treeOps.onDragStart($event, childPath(name), true)"
            @dragend="treeOps.onDragEnd()"
            @dragover="treeOps.onDragOver($event, childPath(name))"
            @drop="treeOps.onDrop($event, childPath(name))">
            <svg aria-hidden="true" class="chev w-3.5 h-3.5 text-muted transition-transform" :class="{ 'rotate-90': isExpanded(childPath(name)) }"
              fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2.5" d="M9 5l7 7-7 7"/>
            </svg>
            <span v-html="ICONS_LOCAL.folder"></span>
            <span v-if="isPrivHit(childPath(name))" class="priv-lock" title="隐私目录，模型不可见" v-html="ICONS_LOCAL.lock"></span>
            <span v-if="isMachineRoot(childPath(name))" class="priv-lock" title="机器区 · 只读" v-html="ICONS_LOCAL.lock"></span>
            <input v-if="treeOps.editing && treeOps.editing.path === childPath(name) && treeOps.editing.mode === 'rename'"
              class="tree-edit w-full px-1 py-0.5 text-sm border border-border rounded outline-none"
              v-model="treeOps.editing.name" @keydown.stop="treeOps.onEditKeydown($event)"
              @compositionstart="treeOps.composing = true" @compositionend="treeOps.composing = false"
              @blur="treeOps.confirmEdit()" @click.stop.prevent v-focus-select>
            <span v-else class="font-medium flex-1 min-w-0 truncate">{{ name }}</span>
            <span class="tree-count ml-auto">{{ child.count }}</span>
            <button v-if="!isMachine(childPath(name))" class="tree-more ml-1 opacity-0 group-hover:opacity-100 w-5 h-5 flex items-center justify-center rounded text-muted hover:text-text"
              @click.stop.prevent="treeOps.openMenu($event, childPath(name), true)" aria-label="操作">
              <svg aria-hidden="true" class="icon icon-xs" viewBox="0 0 24 24"><circle cx="12" cy="5" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="12" cy="19" r="1"/></svg>
            </button>
          </div>
          <div class="tree-children ml-2 pl-1.5 border-l border-border">
            <div class="tree-children-inner space-y-0.5 py-0.5" v-show="isExpanded(childPath(name))">
              <TreeNode :node="child" :dir-path="childPath(name)" :current-path="currentPath"
                @select="$emit('select', $event)"
                @toggle="$emit('toggle', $event)" />
            </div>
          </div>
        </div>
      </template>

      <!-- 机器区空态/hint：index/ 虚拟节点展开但无子项（加载在途/失败/空区）——
           弱提示行不崩树；仅根行挂（深层机器区目录必有文件才会被建出，不存在空态） -->
      <div v-if="isMachineRoot(dirPath) && !node.files.length && !Object.keys(node.dirs).length"
        class="tree-mz-hint px-2 py-1.5 text-xs text-muted">
        <template v-if="treeState.indexState.loading">加载…</template>
        <template v-else-if="treeState.indexState.error">索引清单暂不可用</template>
        <template v-else>空</template>
      </div>

      <!-- 文件 -->
      <div v-for="f in node.files" :key="f.path" class="group">
        <a class="tree-file w-full flex items-center gap-1.5 text-left px-2 py-1.5 rounded-md cursor-pointer"
          :href="docHash(f.path)"
          :class="{ active: f.path === currentPath, 'tree-priv': isPriv(f.path) || isMachine(f.path) }"
          :aria-current="f.path === currentPath ? 'page' : undefined"
          @click.prevent="treeOps.isEditing(f.path) || $emit('select', f.path)"
          @contextmenu.prevent="treeOps.openMenu($event, f.path, false)"
          :draggable="!isMachine(f.path)"
          @dragstart="treeOps.onDragStart($event, f.path, false)"
          @dragend="treeOps.onDragEnd()">
          <input v-if="treeOps.editing && treeOps.editing.path === f.path && treeOps.editing.mode === 'rename'"
            class="tree-edit w-full px-1 py-0.5 text-sm border border-border rounded outline-none"
            v-model="treeOps.editing.name" @keydown.stop="treeOps.onEditKeydown($event)"
            @compositionstart="treeOps.composing = true" @compositionend="treeOps.composing = false"
            @blur="treeOps.confirmEdit()" @click.stop.prevent v-focus-select>
          <span v-else class="font-medium flex-1 truncate">{{ f.name }}</span>
          <button v-if="!isMachine(f.path)" class="tree-more ml-1 opacity-0 group-hover:opacity-100 w-5 h-5 flex items-center justify-center rounded text-muted hover:text-text"
            @click.stop.prevent="treeOps.openMenu($event, f.path, false)" aria-label="操作">
            <svg aria-hidden="true" class="icon icon-xs" viewBox="0 0 24 24"><circle cx="12" cy="5" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="12" cy="19" r="1"/></svg>
          </button>
        </a>
      </div>
    </div>
  `
}

export const FileTree = {
  name: 'FileTree',
  components: { TreeNode },
  props: {
    files: { type: Array, default: () => [] },
    dirs: { type: Array, default: () => [] },
    currentPath: { type: String, default: null },
    // spec 2026-11-23 §7（D6）：桌面=纯文件名筛选（RAG 下拉退役）；移动=现状逐字节不动
    isDesktop: { type: Boolean, default: false },
    loaded: { type: Boolean, default: false }  // 首次 loadDocs 成功落定（backlog #20）：假空态修复——「无匹配文档」只在此后成立
  },
  emits: ['select'],
  setup(props, { emit }) {
    const searchQuery = ref('')
    const expandedDirs = ref(new Set())

    // 骨架屏阈值门（backlog #20）：boot 期 loadDocs 未回——铺树行骨架；首 200ms 门限窗
    // 什么都不渲染（空白优于谎报「无匹配文档」——假空态修复见模板 v-else-if="loaded"）
    const skelOn = useSkeletonGate(() => !props.loaded)

    // 提供给递归子组件（indexState 供机器区 hint 行消费：加载/失败/空三态）
    provide('treeState', { expandedDirs, indexState })

    // ── 桌面纯文件名筛选（spec §7 D6 复位）：path 含词（大小写不敏感，含目录段命中——
    //    祖先链随命中文件的 path 播种自然保留）；空词=全量。零请求、零新端点 ──
    const filterActive = computed(() => props.isDesktop && searchQuery.value.trim().length > 0)
    const filteredFiles = computed(() => {
      if (!filterActive.value) return props.files
      const q = searchQuery.value.trim().toLowerCase()
      return props.files.filter(f => (f.path || '').toLowerCase().includes(q))
    })

    // 构建树形结构
    const tree = computed(() => {
      const root = { dirs: {}, files: [] }
      // 先由后端 dirs 播种目录节点（空文件夹也可见）；筛选态不播空目录——只见命中链
      function ensureDir(path) {
        let node = root
        for (const part of path.split('/')) {
          if (!node.dirs[part]) node.dirs[part] = { dirs: {}, files: [] }
          node = node.dirs[part]
        }
      }
      // 文件行入树（后端 files 与机器区 index-files 清单共用）：按 path 建中间目录，
      // 末段去 .md 为展示名（两清单同口径）
      function feedFiles(list) {
        for (const f of list) {
          const parts = f.path.split('/')
          let node = root
          for (let i = 0; i < parts.length - 1; i++) {
            if (!node.dirs[parts[i]]) node.dirs[parts[i]] = { dirs: {}, files: [] }
            node = node.dirs[parts[i]]
          }
          let name = parts[parts.length - 1]
          if (name.toLowerCase().endsWith('.md')) name = name.slice(0, -3)
          node.files.push({ path: f.path, name })
        }
      }
      if (!filterActive.value) {
        for (const d of props.dirs) ensureDir(d)
        // 机器区虚拟节点：固定注入（不在 props.dirs——后端枚举面排除 index/）；
        // 筛选态与普通目录同规则隐藏（树搜索不覆盖 index/ 内容，既定范围外）。
        // lazy：文件未回（indexState.files=null）时节点在场 count=0，fetch 落地
        // 后 computed 重算补文件（indexState.files 是 reactive 依赖）
        ensureDir(INDEX_ROOT)
        if (Array.isArray(indexState.files)) feedFiles(indexState.files)
      }
      feedFiles(filteredFiles.value)
      // 展示顺序归视图层（locale 感知）：后端 dirs.sort() 只负责序列化确定性，
      // 此处按 collator 重排每个目录节点的子键序与文件序（覆盖到达序/DB 行序）
      function sortNode(node) {
        node.dirs = Object.fromEntries(Object.entries(node.dirs).sort(([a], [b]) => collator.compare(a, b)))
        node.files.sort((x, y) => collator.compare(x.name, y.name))
        for (const child of Object.values(node.dirs)) sortNode(child)
      }
      sortNode(root)
      // 自底向上为每个目录节点挂载递归文件总数（count 含自身直接文件 + 所有子目录）
      function annotate(node) {
        for (const child of Object.values(node.dirs)) annotate(child)
        node.count = countFiles(node)
      }
      annotate(root)
      return root
    })

    function toggleDir(dirPath) {
      if (expandedDirs.value.has(dirPath)) expandedDirs.value.delete(dirPath)
      else {
        expandedDirs.value.add(dirPath)
        // 机器区 lazy fetch：首次展开才拉清单（幂等，缓存命中即 no-op）
        if (dirPath === INDEX_ROOT) ensureIndexFiles()
      }
    }

    function selectFile(path) {
      emit('select', path)
    }

    const manage = inject('manage')
    const fileState = inject('state')
    // 隐私回显（树内搜索下拉，spec §2.5：Web 搜索面不过滤隐私命中——「你看得见、模型看不见」差集可视化）
    const isPriv = p => isPrivacyScoped(fileState.privacyDirs, p)

    // 操作菜单：{ path, isDir, x, y, isRoot } | null
    const menu = ref(null)
    // 行内编辑：{ path, isDir, name, mode: 'rename' | 'new-file' | 'new-folder' } | null
    const editing = ref(null)
    // 根目录新建输入（树流末行，Windows 资源管理器新建效果）：{ mode, name } | null
    const rootInput = ref(null)
    // IME 组合态跟踪（compositionstart 置位 / compositionend 清位）：重命名与新建输入
    // 同一时刻只有一个（editing 与 rootInput 互斥），单旗标够用。blur 确认在组合态跳过
    // ——防半截候选词被失焦确认落盘（回归：输入法失焦误提交）；编辑态保留，用户重新聚焦或 Esc 退出
    const composing = ref(false)
    // 拖拽移动
    const dragPath = ref(null)
    const dragIsDir = ref(false)
    const dropTarget = ref(null)
    const ROOT_TARGET = '__root__'  // dropTarget 哨兵：根目录（nav 非目录行区域）

    // 视口钳制 + 翻转：w-40=160px 宽；菜单高 = 项数*32 + 8
    // 项数：文件夹 = 新建文件/新建文件夹/重命名/删除（移动端 +移动），文件 = 重命名/删除（移动端 +移动）
    // 根菜单（isRoot）= 仅 新建文件/新建文件夹（2 项，固定）
    // 下方放不下时翻到触发点上方（跟随按钮），仍放不下则贴顶
    function openMenu(e, path, isDir, isRoot = false) {
      // 机器区只读：菜单零写项（重命名/删除/移动/新建子类全面抑制）——不弹浮层
      //（空菜单浮层 = 死控件）；⋯ 钮行内已 v-if 隐藏，此为右键路径的抑制点
      if (!isRoot && isMachineZone(path)) return
      const menuW = 160
      const items = isRoot ? 2 : (isDir ? 2 : 0) + (window.innerWidth < 1024 ? 1 : 0) + 2
      const menuH = items * 32 + 8
      const x = e?.clientX != null ? Math.max(0, Math.min(e.clientX, window.innerWidth - menuW)) : null
      let y = e?.clientY != null ? e.clientY : null
      if (y != null && y + menuH > window.innerHeight) y = Math.max(0, y - menuH)
      menu.value = { path, isDir, x, y, isRoot }
    }

    function closeMenu() { menu.value = null }

    // 右键菜单键盘导航（P1-5）
    const menuEl = ref(null)
    let menuNavCleanup = null
    watch(menu, (m) => {
      if (menuNavCleanup) { menuNavCleanup(); menuNavCleanup = null }
      if (m) nextTick(() => {
        if (menuEl.value) menuNavCleanup = initMenuNav(menuEl.value, closeMenu)
      })
    })
    onBeforeUnmount(() => { if (menuNavCleanup) menuNavCleanup() })

    function startRename(path, isDir) {
      if (isMachineZone(path)) return  // 机器区只读（菜单已抑制，二道守卫）
      const name = path.split('/').pop()
      composing.value = false  // 新编辑会话从非组合态起（防上一个输入组合中卸载留下的滞留旗标吞掉 blur 确认）
      editing.value = { path, isDir, name: isDir ? name : (name.endsWith('.md') ? name.slice(0, -3) : name), mode: 'rename' }
      menu.value = null
    }

    function startNew(dirPath, mode) {
      if (isMachineZone(dirPath)) return  // 机器区不得为新建父（根新建不涉，此守卫拦子目录路径）
      composing.value = false  // 同 startRename：新编辑会话从非组合态起
      if (dirPath === '') {
        // 根目录新建：树流末行（Windows 资源管理器「新建文件夹」效果）
        rootInput.value = {
          mode,
          name: mode === 'new-folder' ? '新建文件夹' : '未命名'
        }
        menu.value = null
        // 自动聚焦全选 + 滚进视口（v-if 渲染后 DOM 就绪）
        nextTick(() => {
          const el = document.querySelector('#root-new-input')
          if (el) { el.focus({ preventScroll: true }); el.select(); el.scrollIntoView({ block: 'nearest' }) }
        })
        return
      }
      // 新建输入渲染在该目录子流首位：目录折叠时 tree-children-inner 被 v-show 隐藏，必须先展开
      expandedDirs.value.add(dirPath)
      editing.value = { path: dirPath, isDir: mode === 'new-folder', name: mode === 'new-file' ? '未命名' : '新建文件夹', mode }
      menu.value = null
      // 自动聚焦全选 + 滚进视口（v-if 渲染后 DOM 就绪），对齐根分支
      nextTick(() => {
        const el = document.querySelector('#child-new-input')
        if (el) { el.focus({ preventScroll: true }); el.select(); el.scrollIntoView({ block: 'nearest' }) }
      })
    }

    async function confirmEdit() {
      if (composing.value) return  // IME 组合态 blur：半截候选词不落盘，编辑态保留（重新聚焦或 Esc 退出）
      const ed = editing.value
      if (!ed) return
      editing.value = null
      const name = ed.name.trim()
      if (!name) return
      if (ed.mode === 'rename') {
        // 重命名无法修改后缀：输入带后缀（如 a.md / a.txt）会拼出双扩展名，拦截并提示
        if (/\.\w+$/.test(name)) {
          showToast('名称不能带后缀（如 .md、.txt）：重命名无法修改文件后缀')
          return
        }
        const to = ed.path.replace(/[^/]+$/, name + (ed.isDir ? '' : '.md'))
        if (to === ed.path) return  // 名称未变：跳过 API（否则 to_path 已存在 → 409）
        await manage('rename', { from_path: ed.path, to_path: to })
      } else if (ed.mode === 'new-file') {
        const ok = await manage('create_file', { path: (ed.path ? ed.path + '/' : '') + name + '.md' })
        if (ok) expandedDirs.value.add(ed.path)
      } else {
        const ok = await manage('create_folder', { path: (ed.path ? ed.path + '/' : '') + name })
        if (ok) expandedDirs.value.add(ed.path)
      }
    }

    function onEditKeydown(e) {
      // IME 组合态（中文输入法）Enter 先确认候选词：此时 keydown 带 isComposing=true
      // （部分旧浏览器 keyCode=229），不拦截则选词瞬间误提交重命名/新建（基准 =
      // SearchPanel.onKeydown / AIChatPanel.onKeydown）；Esc 同守（组合期 Esc 归输入法取消组合）
      if (e.isComposing || e.keyCode === 229) return
      if (e.key === 'Enter') { e.preventDefault(); confirmEdit() }
      else if (e.key === 'Escape') editing.value = null
    }

    // nav 级右键：行级 handler 拥有行内点击（事件冒泡上来时 e.target 仍指行内元素）；
    // 此处只捡空白区（树下方空白、行间隙、缩进边线区、"无匹配文档"空态区）
    function onNavContextmenu(e) {
      if (e.target && e.target.closest && e.target.closest('[data-dir], .tree-file, input')) return
      openMenu(e, '', true, true)
    }

    function onRootInputKeydown(e) {
      // IME 组合态守卫（基准同款）：选词 Enter 不得触发根新建确认；Esc 归输入法取消组合
      if (e.isComposing || e.keyCode === 229) return
      if (e.key === 'Enter') { e.preventDefault(); confirmRootInput() }
      else if (e.key === 'Escape') rootInput.value = null
    }

    // 根目录新建确认（树流末行）：先清状态防 blur 二次触发（blur 在 input 被 v-if 卸载时触发）
    function confirmRootInput() {
      if (composing.value) return  // IME 组合态 blur：半截候选词不落盘，输入态保留（重新聚焦或 Esc 退出）
      const r = rootInput.value
      if (!r) return
      rootInput.value = null  // 先清状态
      const name = r.name.trim()
      if (!name) return  // 空名 = 取消，对齐 confirmEdit 口径
      if (r.mode === 'new-folder') {
        manage('create_folder', { path: name })
      } else {
        manage('create_file', { path: name + '.md' })
      }
    }

    // 移动/删除 = docActions 单写面（T5，FileTree 与 RightDock 共用）：菜单上下文收口成参数，
    // 确认后关菜单（行为等价原实现）；话术/写面/刷新零副本
    async function confirmDelete() {
      const m = menu.value
      if (!m) return
      const count = fileState.files.filter(f => f.path === m.path || f.path.startsWith(m.path + '/')).length
      const ok = await confirmDeleteDoc(m.path, m.isDir, count, manage)
      if (ok) menu.value = null
    }

    async function moveItem() {
      const m = menu.value
      if (!m) return
      const ok = await confirmMoveDoc(m.path, manage)
      if (ok) menu.value = null
    }

    function onDragStart(e, path, isDir) {
      if (isMachineZone(path)) return  // 机器区非拖拽源（移出 = 写，后端亦 403；行内 draggable 已 false，此为二道守卫）
      dragPath.value = path
      dragIsDir.value = isDir
      e.dataTransfer.effectAllowed = 'move'
      e.dataTransfer.setData('text/plain', path)
    }

    // 禁止 drop 到自身行；文件可放任意目录（父目录=上移）；
    // 文件夹禁止 drop 到自身子树（target 是 source 后代）：文件系统不可能、后端 400，前端过滤高亮与 API 调用；
    // 机器区子树禁止为移动目标（只读区——无高亮无 drop，后端 403 兜底）
    function canDropOn(dirPath) {
      const p = dragPath.value
      if (!p || p === dirPath) return false
      if (isMachineZone(dirPath)) return false
      if (dragIsDir.value && dirPath.startsWith(p + '/')) return false
      return true
    }

    // 高亮由 dragover 驱动（行内跨子元素持续触发，无需 enter/leave 配对计数）；
    // 切行时直接改 dropTarget，旧行高亮随 class 绑定自动消失
    function onDragOver(e, dirPath) {
      if (!canDropOn(dirPath)) return
      e.preventDefault()
      if (dropTarget.value !== dirPath) dropTarget.value = dirPath
    }

    // nav 级兜底：行 handler 先于本 handler 执行（冒泡）；
    // 目录行上则与行级写入同值（幂等）。根底色仅在 nav 自身背景（树下方空白）显示——
    // 文件行/行间隙/border 条若也算根目标，指针在树内移动时会在「行高亮↔根底色」间高频切换（闪烁）
    function onNavDragOver(e) {
      const row = e.target.closest('.tree-row')
      const dirPath = row?.dataset.dir || null
      if (dirPath && canDropOn(dirPath)) {
        e.preventDefault()
        if (dropTarget.value !== dirPath) dropTarget.value = dirPath
      } else if (!row && e.target === e.currentTarget) {
        e.preventDefault()
        if (dropTarget.value !== ROOT_TARGET) dropTarget.value = ROOT_TARGET
      } else if (dropTarget.value) {
        dropTarget.value = null  // 文件行/间隙/自身行：清除高亮
      }
    }

    async function onNavDrop(e) {
      e.preventDefault()
      dropTarget.value = null
      const from = e.dataTransfer.getData('text/plain') || dragPath.value
      dragPath.value = null
      if (!from || isMachineZone(from)) return  // 机器区源非移动对象（二道守卫）
      const name = from.split('/').pop()
      if (from === name) return  // 已在根目录：no-op（否则 to_path 已存在 → 409）
      await manage('move', { from_path: from, to_path: name })
    }

    // 拖拽结束（drop 或 Esc/拖出窗口取消）：清状态，防高亮残留
    function onDragEnd() {
      dragPath.value = null
      dragIsDir.value = false
      dropTarget.value = null
    }

    async function onDrop(e, targetDir) {
      e.preventDefault()
      e.stopPropagation()  // 防冒泡到 nav onNavDrop 重复移动
      dropTarget.value = null
      const from = e.dataTransfer.getData('text/plain') || dragPath.value
      if (!from || isMachineZone(from) || !canDropOn(targetDir)) return  // 机器区源/目标皆拒；必须在清空 dragPath 前检查（canDropOn 读它）
      dragPath.value = null
      const name = from.split('/').pop()
      const to = targetDir + '/' + name
      if (to === from) return  // 已在此目录：no-op（否则 to_path 已存在 → 409）
      await manage('move', { from_path: from, to_path: to })
    }

    // treeOps 供 TreeNode 递归层 inject；reactive() 使内部 ref 在子组件模板中自动解包
    // 行内编辑态判定（bug 4a2249fc 两层之二）：该行正在 rename/新建时，行级 click/keydown 让位，
    // 挡行 padding/边缘点击。两层之一 = 行是 <a href="#doc/…">（P1-4 深链），行内 input/⋯ 的
    // click 即使 .stop 仍激活祖先 <a>（activation behavior 走 hashchange→openDoc），故须 .prevent。
    function isEditing(path) { return !!editing.value && editing.value.path === path }
    const treeOps = reactive({ menu, editing, composing, openMenu, closeMenu, startRename, startNew, confirmEdit, onEditKeydown, confirmDelete, moveItem, dragPath, dragIsDir, dropTarget, onDragStart, onDragEnd, canDropOn, onDragOver, onDrop, isEditing })
    provide('treeOps', treeOps)

    // ============ RAG 搜索下拉框（共享控制器，spec §4.3）============
    // 控制器状态容器：字段必须是 ref（控制器经 .value 读写）；
    // 不能包 reactive——reactive 会自动解包 ref，.value 即变 undefined
    const searchState = {
      results: ref([]),
      loading: ref(false),
      activeIndex: ref(-1),
      moreLoading: ref(false),  // 显式 fuzzy 请求进行中（「展示更多」点击后）
      fuzzyDone: ref(false)     // fuzzy 通道已关闭（跑过 / 零命中已耗尽 / 请求失败）
    }
    // 控制器惰性创建（spec §7：桌面支路永不实例化——零 debounce、零请求、零连接面）。
    // 状态容器与工厂解耦：桌面态这些 ref 恒空，模板下拉本身已被 isDesktop 门隐藏。
    let search = null
    function ensureSearch() {
      if (!search) search = createSearchController({
        api, topK: SEARCH_TOP_K, debounceMs: 300, state: searchState,
        focusInput() {
          const input = document.querySelector('#search-input')
          if (input) input.focus({ preventScroll: true }) // 保证 ArrowUp/Down 继续可用
        },
        onSearchComplete() { fileState.recallDataVersion++ } // §2 D2 事件失效：搜索完成 → 监控页 L2 静默重拉
      })
      return search
    }
    const { results, loading, activeIndex, moreLoading, fuzzyDone } = searchState
    const searchOpen = computed(() => searchQuery.value.trim().length > 0)

    // 数据整形：每个 segment 展开为独立项（同一文件多项连续排列）
    const shapedResults = computed(() => shapeSegments(results.value))
    const shownRowCount = computed(() => countRows(results.value))

    // combobox 微契约（spec §1.7）：option id 单源 helper —— input 的 aria-activedescendant
    // 与每行的 :id 都只经它拼接（字面量全文件恰一处，两侧漂移即被静态钉打回）
    const resultOptId = i => `ts-opt-${i}`

    // 300ms 尾随防抖；query 变化即重置状态，回到 relaxed。桌面走纯客户端筛选（§7）
    watch(searchQuery, (q) => { if (!props.isDesktop) ensureSearch().setInput(q) })

    // 桌面筛选联动：命中路径自动展开（扩词后新命中的链也补展开——watch 源含 query）；
    // 进/退筛选态间快照复位，用户原有折叠序不丢
    let filterSnapshot = null
    watch([searchQuery, () => props.isDesktop], () => {
      if (filterActive.value) {
        if (filterSnapshot === null) filterSnapshot = new Set(expandedDirs.value)
        for (const f of filteredFiles.value) expandToPath(f.path)
      } else if (filterSnapshot !== null) {
        expandedDirs.value = filterSnapshot
        filterSnapshot = null
      }
    })

    // 点击落账（spec 2026-11-13 §4）：via=search + query（产出当前结果的
    // keywords）+ rank（1-based 项序号）；select（openDoc）之前发出、不 await
    function pickResult(item, i) {
      api.recallClick({ path: item.path, via: 'search', query: ensureSearch().lastQuery(), rank: i + 1 })
      emit('select', item.path, item.heading)
      searchQuery.value = ''
      search.resetToIdle()
    }

    function onKeydown(e) {
      // IME 组合态守卫（基准 = SearchPanel.onKeydown）：组合期 Enter 先确认候选词，
      // 不拦截则移动支路 pickResult→openDoc 误跳转；桌面支路 Esc 清词同让位输入法取消组合
      if (e.isComposing || e.keyCode === 229) return
      if (props.isDesktop) {
        // 桌面纯筛选：下拉不存在，仅 Esc 清词（↑↓/Enter 无对象可导航）。
        // stopPropagation 承重：不放行则同键冒泡进全局 Esc 链（escTarget=drawer）——
        // 「Esc 清搜索框」连带收抽屉（2026-11-23 用户目检抓获）。移动支路逐字节不动。
        if (e.key === 'Escape') { searchQuery.value = ''; e.stopPropagation() }
        return
      }
      if (e.key === 'ArrowDown') {
        e.preventDefault()
        activeIndex.value = Math.min(activeIndex.value + 1, shapedResults.value.length - 1)
        scrollActiveIntoView()
      } else if (e.key === 'ArrowUp') {
        e.preventDefault()
        activeIndex.value = Math.max(activeIndex.value - 1, 0)
        scrollActiveIntoView()
      } else if (e.key === 'Enter') {
        const idx = activeIndex.value >= 0 ? activeIndex.value : 0
        if (shapedResults.value[idx]) pickResult(shapedResults.value[idx], idx)
      } else if (e.key === 'Escape') {
        searchQuery.value = ''
        search.resetToIdle()
      }
    }

    function scrollActiveIntoView() {
      const el = document.querySelector('#file-tree .search-item.active')
      if (el) el.scrollIntoView({ block: 'nearest' })
    }

    // 外部点击关闭（mousedown on document）
    function onDocMouseDown(e) {
      const container = document.querySelector('#file-tree .relative')
      if (container && !container.contains(e.target)) {
        searchQuery.value = ''
        search.resetToIdle()
      }
    }

    watch(searchOpen, (open) => {
      // 外点关闭只在移动下拉态有意义（桌面筛选态点树行是正操作，清词即误伤）
      if (open && !props.isDesktop) document.addEventListener('mousedown', onDocMouseDown)
      else document.removeEventListener('mousedown', onDocMouseDown)
    })
    // 评审 B10：跨断点清零——移动下拉开着切桌面，watch(searchOpen) 不再触发、
    // mousedown 监听残留（桌面下第一次点外会清掉筛选词）。换壳同点摘除
    watch(() => props.isDesktop, (desk) => {
      if (desk) document.removeEventListener('mousedown', onDocMouseDown)
    })

    // ============ 搜索跳转联动（spec §4.1）============
    // 展开 path 的所有祖先前缀（幂等：Set 去重）；机器区前缀触发 lazy fetch
    //（深链 #doc/index/x.md / F2 定位不走 toggleDir，此路同须补展开即拉）
    function expandToPath(path) {
      if (!path) return
      const parts = path.split('/')
      let prefix = ''
      for (let i = 0; i < parts.length - 1; i++) {
        prefix = prefix ? prefix + '/' + parts[i] : parts[i]
        expandedDirs.value.add(prefix)
        if (prefix === INDEX_ROOT) ensureIndexFiles()
      }
    }

    // 当前文档行滚动到可视区中部（active class 由 currentPath prop 驱动）
    async function revealActive() {
      await nextTick()
      const el = document.querySelector('#file-tree .tree-file.active')
      if (el) el.scrollIntoView({ block: 'center' })
    }

    // 收起全部文件夹（spec §4.2）
    function collapseAll() {
      expandedDirs.value.clear()
    }

    // 常规树点击/路由变化：展开到当前文档并滚动（幂等）
    watch(() => props.currentPath, (p) => {
      if (p) {
        expandToPath(p)
        revealActive()
      }
    })

    onBeforeUnmount(() => {
      document.removeEventListener('mousedown', onDocMouseDown)
      if (search) search.destroy()
    })

    return {
      searchQuery, tree, toggleDir, selectFile, skelOn, composing,
      results, loading, activeIndex, searchOpen, shapedResults, pickResult, onKeydown, resultOptId,
      ICONS, menu, menuEl, editing, rootInput, closeMenu, startNew, startRename, confirmDelete, moveItem,
      onNavContextmenu, onRootInputKeydown, confirmRootInput,
      onNavDragOver, onNavDrop, ROOT_TARGET,
      moreLoading, fuzzyDone, showMore: () => { if (search) search.showMore() }, shownRowCount, SEARCH_TOP_K,
      docHash,
      expandToPath, revealActive, collapseAll,
      isPriv
    }
  },
  template: `
    <div id="file-tree" class="file-tree h-full flex flex-col min-h-0">
      <div class="sp-input">
        <svg aria-hidden="true" class="sp-q-ic" viewBox="0 0 24 24"><circle cx="11" cy="11" r="8"/><path d="M21 21l-4.35-4.35"/></svg>
        <input id="search-input" v-model="searchQuery" type="text" class="sp-q-input"
          role="combobox" aria-controls="tree-search-results"
          :aria-expanded="searchOpen && shapedResults.length > 0"
          :aria-activedescendant="activeIndex >= 0 && activeIndex < shapedResults.length ? resultOptId(activeIndex) : undefined"
          :placeholder="isDesktop ? '按文件名筛选' : '快速跳转… #tag 按标签搜'" @keydown="onKeydown">
        <button v-if="searchQuery" class="sp-q-clear" title="清除" aria-label="清除" @click="searchQuery = ''">
          <svg aria-hidden="true" viewBox="0 0 24 24"><path d="M18 6L6 18M6 6l12 12"/></svg>
        </button>

        <!-- RAG 搜索下拉框：listbox 容器（combobox 微契约，spec §1.7）。
             状态行（加载/无匹配/展示更多/已耗尽）留在 listbox 内但为无 role 的普通节点——
             不进 role=option（假 option 会被 aria-activedescendant 导航邻域误认作可选项） -->
        <div id="tree-search-results" role="listbox" class="search-dropdown" v-show="!isDesktop && searchOpen">
          <!-- 加载（单请求 relaxed；零命中时服务端同请求内已回退 fuzzy） -->
          <div v-if="loading && !results.length" class="search-loading">
            <span class="search-spinner"></span>
            <span>搜索中…</span>
          </div>
          <!-- 全空终态：relaxed → fuzzy 回退后仍零结果 -->
          <div v-else-if="!loading && !results.length && fuzzyDone" class="search-empty">
            <div class="search-empty-title">无匹配</div>
            <div class="search-empty-hint">换个关键词试试</div>
          </div>
          <!-- 结果 -->
          <button v-for="(item, i) in shapedResults" :key="item.path + '-' + i"
            role="option" :id="resultOptId(i)" tabindex="-1" :aria-selected="i === activeIndex"
            class="search-item" :class="{ active: i === activeIndex }"
            :title="item.path"
            @click="pickResult(item, i)" @mouseenter="activeIndex = i">
            <div class="flex items-center gap-1.5">
              <span class="search-item-name">{{ item.name }}</span>
              <span v-if="isPriv(item.path)" class="priv-lock" title="隐私目录，模型不可见" v-html="ICONS.lock"></span>
            </div>
            <div v-if="item.heading" class="search-item-heading mt-0.5" :title="item.heading">{{ item.heading }}</div>
          </button>
          <!-- 底部区域：显式 fuzzy 请求进行中 → "展示更多"按钮（relaxed 有命中且 fuzzy 未跑）→ 耗尽终态 -->
          <div v-if="moreLoading && results.length > 0" class="search-prefetching">
            <span class="search-spinner search-spinner-sm"></span>
            <span>正在加载更多…</span>
          </div>
          <div v-else-if="!moreLoading && !fuzzyDone && results.length > 0" class="search-more-wrap">
            <button class="search-more" @click="showMore">
              <svg aria-hidden="true" class="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 9l-7 7-7-7"/>
              </svg>
              展示更多
            </button>
          </div>
          <div v-else-if="!moreLoading && fuzzyDone && results.length > 0" class="search-more-no">
            已展示全部 {{ shownRowCount }} 条匹配
          </div>
        </div>
      </div>
      <nav class="tree-scroll flex-1 min-h-0 overflow-y-auto scroll-thin px-2 pb-4 space-y-0.5 text-sm" v-show="isDesktop || !searchOpen"
        :class="{ 'tree-drop-root': dropTarget === ROOT_TARGET }"
        @dragover="onNavDragOver($event)"
        @drop="onNavDrop($event)"
        @contextmenu.prevent="onNavContextmenu($event)">
        <!-- 骨架屏（backlog #20）：boot 期铺树行（缩进级 = 内联 padding-left）；假空态修复——
             「无匹配文档」挪进 v-else-if="loaded"：加载期谎报空树比空白更糟，首 200ms 门限窗宁空白 -->
        <div v-if="skelOn" class="tree-skel" aria-hidden="true">
          <div class="tree-skel-row"><span class="sk-bar" style="width:44%"></span></div>
          <div class="tree-skel-row" style="padding-left:22px"><span class="sk-bar" style="width:58%"></span></div>
          <div class="tree-skel-row" style="padding-left:22px"><span class="sk-bar" style="width:50%"></span></div>
          <div class="tree-skel-row" style="padding-left:22px"><span class="sk-bar" style="width:64%"></span></div>
          <div class="tree-skel-row"><span class="sk-bar" style="width:36%"></span></div>
          <div class="tree-skel-row" style="padding-left:22px"><span class="sk-bar" style="width:56%"></span></div>
          <div class="tree-skel-row" style="padding-left:36px"><span class="sk-bar sk-faint" style="width:42%"></span></div>
        </div>
        <template v-else-if="loaded">
          <div v-if="!tree.files.length && !Object.keys(tree.dirs).length"
            class="text-muted text-xs px-2 py-3 text-center">无匹配文档</div>
          <TreeNode :node="tree" dir-path="" :current-path="currentPath"
            @select="selectFile"
            @toggle="toggleDir" />
          <!-- 根目录新建：树流末行（Windows 资源管理器「新建文件夹」效果） -->
          <div v-if="rootInput" class="flex items-center gap-1.5 px-2 py-1.5 rounded-lg">
            <span v-if="rootInput.mode === 'new-folder'" class="w-4 inline-flex" v-html="ICONS.folder"></span>
            <input id="root-new-input" type="text"
              class="tree-edit w-full px-1 py-0.5 text-sm border border-border rounded outline-none"
              v-model="rootInput.name"
              @keydown="onRootInputKeydown($event)"
              @compositionstart="composing = true" @compositionend="composing = false"
              @blur="confirmRootInput()">
          </div>
        </template>
      </nav>

      <!-- 操作菜单浮层：Teleport 到 body —— 菜单是 fixed 顶层浮层，放在面板子树内会被
           .panel-shell 困住（≤1023px 时其 transform 成为 fixed 包含块 + 层叠上下文，
           overflow:hidden 还会裁切），z-50 无法与主内容区/控制台竞争。
            data-tree-menu：菜单在 body 顶层不在 .panel-shell 子树——抽屉「点外关闭」守卫须
            豁免它（点菜单项=点内），同 data-drawer-entry 入口粒度先例（AGENTS.md 红线） -->
      <Teleport to="body">
        <div v-if="menu" data-tree-menu class="fixed inset-0 z-40" aria-hidden="true" @click="closeMenu" @contextmenu.prevent="closeMenu"></div>
        <div v-if="menu" data-tree-menu ref="menuEl" role="menu" class="fixed z-50 w-40 bg-surface border border-border rounded-lg shadow-lg py-1"
          :style="{ left: menu.x + 'px', top: menu.y + 'px' }">
          <button v-if="menu.isDir" role="menuitem" class="w-full text-left px-3 py-2 text-xs hover:bg-[color-mix(in_srgb,var(--brass)_10%,transparent)]"
            @click="startNew(menu.path, 'new-file')">新建文件</button>
          <button v-if="menu.isDir" role="menuitem" class="w-full text-left px-3 py-2 text-xs hover:bg-[color-mix(in_srgb,var(--brass)_10%,transparent)]"
            @click="startNew(menu.path, 'new-folder')">新建文件夹</button>
          <button v-if="!menu.isRoot" role="menuitem" class="w-full text-left px-3 py-2 text-xs hover:bg-[color-mix(in_srgb,var(--brass)_10%,transparent)]"
            @click="startRename(menu.path, menu.isDir)">重命名</button>
          <button v-if="!menu.isRoot" role="menuitem" class="w-full text-left px-3 py-2 text-xs hover:bg-[color-mix(in_srgb,var(--brass)_10%,transparent)]"
            @click="moveItem()">移动</button>
          <button v-if="!menu.isRoot" role="menuitem" class="w-full text-left px-3 py-2 text-xs text-red-700 hover:bg-[color-mix(in_srgb,var(--brass)_10%,transparent)]"
            @click="confirmDelete()">移入回收站</button>
        </div>
      </Teleport>
    </div>
  `
}
