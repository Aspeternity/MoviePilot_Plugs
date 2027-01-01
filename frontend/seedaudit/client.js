// 支持 MP 的统一响应及直接返回的插件数据。
export async function request(props, endpoint, params = {}, method = 'get', signal) {
  const url = 'plugin/' + encodeURIComponent(props.pluginId) + '/' + endpoint
  const options = { params, signal, feedback: 'silent' }
  const body = method === 'post'
    ? await props.api.post(url, {}, options)
    : await props.api.get(url, options)
  if (!body || body.success === false) throw new Error('请求失败')
  return body.success === true && Object.hasOwn(body, 'data') ? body.data : body
}

export const labels = {
  missing: '文件缺失', mismatch: '大小异常', review: '待复核', watch: '观察中',
  shared: '多任务引用', protected: '保护项', normal: '单任务引用',
}

export function timestamp(seconds) {
  return seconds ? new Date(seconds * 1000).toLocaleString('zh-CN', { hour12: false }) : '暂无'
}

export function bytes(value) {
  if (value == null) return '文件不在原路径'
  let unit = 0
  while (value >= 1024 && unit < 5) { value /= 1024; unit++ }
  return Number(value.toFixed(2)) + ' ' + ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB'][unit]
}
