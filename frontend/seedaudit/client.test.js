import assert from 'node:assert/strict'
import test from 'node:test'
import {
  groupBadge,
  isValidAbsoluteDir,
  listLocalDirectories,
  normalizePath,
  parsePaths,
  pathsConflict,
  pctText,
  protectedReason,
  savePluginConfig,
  shortHash,
  shortLabels,
  shortSite,
  splitGroupFiles,
  splitRelativePath,
  validateDirectorySets,
} from './client.js'

test('normalizePath and parsePaths normalize separators and deduplicate', () => {
  assert.equal(normalizePath(' /PT//RSS/保种/ '), '/PT/RSS/保种')
  assert.equal(normalizePath('/'), '/')
  assert.equal(normalizePath('F:\\Downloads\\PT\\'), 'F:/Downloads/PT')
  assert.deepEqual(
    parsePaths('/PT/RSS/保种/\n\n/PT/RSS/保种\n/video/media/'),
    ['/PT/RSS/保种', '/video/media'],
  )
})

test('isValidAbsoluteDir and pathsConflict enforce segment boundaries', () => {
  assert.equal(isValidAbsoluteDir('/'), false)
  assert.equal(isValidAbsoluteDir('relative/path'), false)
  assert.equal(isValidAbsoluteDir('/PT/../etc'), false)
  assert.equal(isValidAbsoluteDir('/PT/RSS/保种'), true)
  assert.equal(pathsConflict('/PT/RSS', '/PT/RSS/保种'), true)
  assert.equal(pathsConflict('/PT/RSS', '/PT/RSS2'), false)
})

test('validateDirectorySets flags nested roots and libraries', () => {
  const ok = validateDirectorySets(['/PT/RSS/保种'], ['/video/media'])
  assert.equal(ok.summary, '')
  const nested = validateDirectorySets(['/PT'], ['/PT/media'])
  assert.match(nested.summary, /不可重复或嵌套/)
  assert.ok(nested.rootErrors['/PT'])
  assert.ok(nested.libErrors['/PT/media'])
})

test('savePluginConfig uses PUT plugin/{id} directly and falls back when absent', async () => {
  const calls = []
  const props = {
    pluginId: 'SeedAudit',
    api: {
      async put(url, payload, opts) {
        calls.push({ url, payload, opts })
        return { success: true }
      },
    },
  }
  const res = await savePluginConfig(props, { roots: '/PT/RSS/保种', excluded: ['k1'] })
  assert.deepEqual(res, { direct: true })
  assert.equal(calls.length, 1)
  assert.equal(calls[0].url, 'plugin/SeedAudit')
  assert.deepEqual(calls[0].payload.excluded, ['k1'])

  const fallback = await savePluginConfig({ pluginId: 'SeedAudit', api: {} }, { roots: '/PT' })
  assert.deepEqual(fallback, { direct: false })

  await assert.rejects(
    savePluginConfig({ pluginId: 'SeedAudit', api: { async put() { return { success: false, message: '无权限' } } } }, {}),
    /无权限/,
  )
})

test('listLocalDirectories keeps only directories, strips trailing slashes, and sorts hidden last', async () => {
  const props = {
    pluginId: 'SeedAudit',
    api: {
      async post(url, body) {
        assert.equal(url, 'storage/list')
        assert.equal(body.storage, 'local')
        assert.equal(body.path, '/PT')
        return [
          { type: 'file', name: 'movie.mkv', path: '/PT/movie.mkv' },
          { type: 'dir', name: '.hidden', path: '/PT/.hidden/' },
          { type: 'dir', name: 'RSS', path: '/PT/RSS/' },
          { type: 'dir', name: 'Archive', path: '/PT/Archive/' },
        ]
      },
    },
  }
  const dirs = await listLocalDirectories(props, '/PT/')
  assert.deepEqual(dirs, [
    { path: '/PT/Archive', name: 'Archive' },
    { path: '/PT/RSS', name: 'RSS' },
    { path: '/PT/.hidden', name: '.hidden' },
  ])
})

test('splitRelativePath separates relative directory and suppresses redundant single-folder names', () => {
  assert.deepEqual(
    splitRelativePath('/PT/RSS/保种/Movie/video.mkv', '/PT/RSS/保种'),
    { dir: 'Movie', name: 'video.mkv' },
  )
  assert.deepEqual(
    splitRelativePath('/PT/RSS/保种/A.New.Dawn/A.New.Dawn.mkv', '/PT/RSS/保种'),
    { dir: '', name: 'A.New.Dawn.mkv' },
  )
  assert.deepEqual(
    splitRelativePath('/PT/RSS/保种/single.mkv', '/PT/RSS/保种'),
    { dir: '', name: 'single.mkv' },
  )
})

test('protectedReason, pctText, shortSite, and groupBadge explain protection and cross-seeding clearly', () => {
  assert.equal(protectedReason({ path: '/PT/a/poster.jpg', nlink: 1, symbolic: false }), '外挂元数据')
  assert.equal(protectedReason({ path: '/PT/a/Thumbs.db', nlink: 1, symbolic: false }), '系统缓存文件')
  assert.equal(protectedReason({ path: '/PT/a/.DS_Store', nlink: 1, symbolic: false }), '系统缓存文件')
  assert.equal(protectedReason({ path: '/PT/a/desktop.ini', nlink: 1, symbolic: false }), '系统缓存文件')
  assert.equal(protectedReason({ path: '/PT/a/video.mkv', nlink: 2, symbolic: false }), '硬链接 ×2')
  assert.equal(protectedReason({ path: '/PT/a/link.mkv', nlink: 1, symbolic: true }), '软链接关联')
  assert.equal(protectedReason({ path: '/PT/a/file.!qb', nlink: 1, symbolic: false }), '下载临时文件')
  assert.equal(protectedReason({ path: '/PT/a/Sample/1.mkv', nlink: 1, symbolic: false }), '隐藏或样本文件')
  assert.equal(pctText(643, 1000), '64.3%')
  assert.equal(pctText(1, 5000), '<0.1%')
  assert.equal(shortSite('tracker.keepfrds.com'), 'keepfrds.com')
  assert.deepEqual(groupBadge({ missing: 2, mismatch: 0, task_count: 2, site_count: 2 }), { kind: 'missing', text: '缺 2 文件' })
  assert.deepEqual(groupBadge({ missing: 0, mismatch: 0, task_count: 3, site_count: 2 }), { kind: 'shared', text: '2 站辅种' })
  assert.deepEqual(groupBadge({ missing: 0, mismatch: 0, task_count: 2, site_count: 1 }), { kind: 'shared', text: '2 任务' })
  assert.deepEqual(groupBadge({ missing: 0, mismatch: 0, task_count: 1, site_count: 1 }), { kind: 'normal', text: '单站' })
  assert.equal(shortLabels.normal, '单站')
  assert.equal(shortLabels.shared, '多站')
  assert.equal(shortLabels.protected, '保护')
  assert.equal(shortHash('41fb31cd7aaf34b1012ce9ec8a03cea0338693c0'), '41fb31cd…338693c0')
  assert.equal(shortHash('abcd1234'), 'abcd1234')

  const grouped = splitGroupFiles([
    { path: '/PT/RSS/保种/OpenCD/Album/00.cover.m3u', size: 269 },
    { path: '/PT/RSS/保种/OpenCD/Album/01.track.flac', size: 1024 },
  ], '/PT/RSS/保种')
  assert.equal(grouped.dir, '/PT/RSS/保种/OpenCD/Album')
  assert.deepEqual(grouped.items.map(i => i.relName), ['00.cover.m3u', '01.track.flac'])

  const nested = splitGroupFiles([
    { path: '/PT/RSS/保种/Bluray/BDMV/index.bdmv', size: 120 },
    { path: '/PT/RSS/保种/Bluray/BDMV/STREAM/00001.m2ts', size: 9000 },
  ], '/PT/RSS/保种')
  assert.equal(nested.dir, '/PT/RSS/保种/Bluray/BDMV')
  assert.deepEqual(nested.items.map(i => i.relName), ['index.bdmv', 'STREAM/00001.m2ts'])
})
