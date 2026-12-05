if (WScript.Arguments.length !== 1) WScript.Quit(2);
var shell = new ActiveXObject("WScript.Shell");
WScript.Quit(shell.Run(WScript.Arguments.Item(0), 0, true));
