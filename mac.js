// osascript -l JavaScript mac.js ; input is JSON on stdin, never JavaScript source.
ObjC.import('Foundation')
function run() {
  const bytes = $.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile
  const p = JSON.parse(ObjC.unwrap($.NSString.alloc.initWithDataEncoding(bytes, $.NSUTF8StringEncoding)))
  const app = Application.currentApplication()
  app.includeStandardAdditions = true
  try { app.activate() } catch (_) {}
  const title = "Codex Router"
  try {
    if (p.type === "folder") return String(app.chooseFolder({withPrompt:p.text}))
    if (p.type === "choose") {
      const row = app.chooseFromList(p.rows,{withTitle:title,withPrompt:p.text,okButtonName:"Выбрать",cancelButtonName:"Отмена"})
      return row ? String(row[0]) : ""
    }
    const options = {withTitle:title, buttons:p.buttons, defaultButton:p.buttons[p.buttons.length-1]}
    if (p.input) options.defaultAnswer = ""
    if (p.buttons.includes("Отмена")) options.cancelButton="Отмена"
    const result = app.displayDialog(p.text,options)
    return p.input ? result.textReturned : result.buttonReturned
  } catch (e) {
    if (e.errorNumber === -128 || String(e).includes("(-128)")) return ""
    throw e
  }
}
