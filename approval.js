// osascript reads JSON from stdin. Show long shell commands in full, as plain text.
ObjC.import('AppKit')

function run() {
  const bytes = $.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile
  const p = JSON.parse(ObjC.unwrap($.NSString.alloc.initWithDataEncoding(bytes, $.NSUTF8StringEncoding)))
  const app = $.NSApplication.sharedApplication
  app.setActivationPolicy($.NSApplicationActivationPolicyAccessory)
  const alert = $.NSAlert.alloc.init
  alert.messageText = 'Codex Router • Запрос разрешения'
  alert.informativeText = p.warning + '\n\nПроект • ' + p.project + '\nБез ответа через 2 минуты запрос будет отклонён.'

  if (p.details) {
    const scroll = $.NSScrollView.alloc.initWithFrame($.NSMakeRect(0, 0, 540, 230))
    scroll.hasVerticalScroller = true
    scroll.borderType = $.NSBezelBorder
    const text = $.NSTextView.alloc.initWithFrame(scroll.contentView.bounds)
    text.editable = false
    text.richText = false
    text.font = $.NSFont.userFixedPitchFontOfSize(12)
    text.verticallyResizable = true
    text.horizontallyResizable = false
    text.autoresizingMask = $.NSViewWidthSizable
    text.textContainer.widthTracksTextView = true
    text.string = p.details
    scroll.documentView = text
    alert.accessoryView = scroll
  }
  // Only the second button can approve. Keep the default action on decline.
  const deny = alert.addButtonWithTitle('Отклонить')
  alert.addButtonWithTitle('Разрешить')
  deny.keyEquivalent = '\u001b'
  alert.window.defaultButtonCell = deny.cell
  app.activateIgnoringOtherApps(true)
  return Number(alert.runModal) === Number($.NSAlertSecondButtonReturn) ? 'accept' : 'decline'
}
