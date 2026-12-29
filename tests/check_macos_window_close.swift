@main
enum CheckMacOSWindowClose {
    static func main() {
        var normal = MainWindowCloseState()
        precondition(normal.requestClose(isFullScreen: false) == .hide)

        var fullScreen = MainWindowCloseState()
        precondition(fullScreen.requestClose(isFullScreen: true) == .exitFullScreen)
        precondition(fullScreen.requestClose(isFullScreen: true) == .none)
        precondition(fullScreen.finishTransition(.exiting, isFullScreen: false) == .hide)
        precondition(fullScreen.finishTransition(.exiting, isFullScreen: false) == .none)

        var entering = MainWindowCloseState()
        entering.beginTransition(.entering)
        precondition(entering.requestClose(isFullScreen: false) == .none)
        precondition(entering.finishTransition(.entering, isFullScreen: true) == .exitFullScreen)
        precondition(entering.finishTransition(.exiting, isFullScreen: false) == .hide)

        var exiting = MainWindowCloseState()
        exiting.beginTransition(.exiting)
        precondition(exiting.requestClose(isFullScreen: true) == .none)
        precondition(exiting.finishTransition(.exiting, isFullScreen: false) == .hide)

        var reopening = MainWindowCloseState()
        precondition(reopening.requestClose(isFullScreen: true) == .exitFullScreen)
        reopening.reopen()
        precondition(reopening.finishTransition(.exiting, isFullScreen: false) == .none)

        var exitFailed = MainWindowCloseState()
        precondition(exitFailed.requestClose(isFullScreen: true) == .exitFullScreen)
        exitFailed.failExit()
        precondition(exitFailed.finishTransition(.exiting, isFullScreen: true) == .none)
        precondition(exitFailed.requestClose(isFullScreen: true) == .exitFullScreen)
        precondition(exitFailed.finishTransition(.exiting, isFullScreen: false) == .hide)

        var enterFailed = MainWindowCloseState()
        enterFailed.beginTransition(.entering)
        precondition(enterFailed.requestClose(isFullScreen: false) == .none)
        precondition(enterFailed.finishTransition(.entering, isFullScreen: false) == .hide)

        var manualExit = MainWindowCloseState()
        manualExit.beginTransition(.exiting)
        precondition(manualExit.finishTransition(.exiting, isFullScreen: false) == .none)

        var lateEnter = MainWindowCloseState()
        lateEnter.beginTransition(.entering)
        precondition(lateEnter.requestClose(isFullScreen: true) == .none)
        lateEnter.beginTransition(.exiting)
        precondition(lateEnter.finishTransition(.entering, isFullScreen: true) == .none)
        precondition(lateEnter.finishTransition(.exiting, isFullScreen: false) == .hide)
        print("Window close state passed all 9 scenarios.")

        var startup = CockpitStartGate()
        precondition(startup.begin(at: 120))
        precondition(!startup.begin(at: 121))
        precondition(!startup.begin(at: 145))
        startup.finish()
        precondition(startup.begin(at: 145))
        startup.finish()
        precondition(!startup.begin(at: 150))
        precondition(startup.begin(at: 165))
        precondition(CockpitStartGate.arguments(uid: 501) == ["kickstart", "gui/501/local.dual-mac-fleet-cockpit"])
        print("Cold-start backoff and non-destructive service launch passed.")
    }
}
