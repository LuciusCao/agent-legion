/** 保存失败提示；无错误时不渲染。 */
export function SaveErrorAlert(props: { message: string | null }) {
  if (!props.message) return null
  return (
    <div
      className="error-text"
      role="alert"
      style={{ color: '#d32f2f', marginTop: 12 }}
    >
      {props.message}
    </div>
  )
}
