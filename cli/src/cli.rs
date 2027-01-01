//! 인자를 명령으로 바꾼다.

use std::ffi::OsString;

#[derive(Debug, PartialEq)]
pub(crate) enum Command {
    Version,
    PromptHook,
}

pub(crate) fn parse(args: impl IntoIterator<Item = OsString>) -> Option<Command> {
    let args: Vec<OsString> = args.into_iter().collect();
    match args.as_slice() {
        [only] if only == "--version" => Some(Command::Version),
        [only] if only == "prompt-hook" => Some(Command::PromptHook),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_exact_commands_are_accepted() {
        let parse = |args: &[&str]| parse(args.iter().map(OsString::from));
        assert_eq!(parse(&["--version"]), Some(Command::Version));
        assert_eq!(parse(&["prompt-hook"]), Some(Command::PromptHook));
        for unknown in [
            &[][..],
            &["list"],
            &["prompt-hook", "extra"],
            &["--Version"],
        ] {
            assert_eq!(parse(unknown), None, "{unknown:?}");
        }
    }
}
