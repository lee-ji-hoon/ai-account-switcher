use super::{Error, Value, parse};

fn text(value: &str) -> Value {
    Value::Text(value.to_string())
}

#[test]
fn values_keep_field_order_and_number_letters() {
    let parsed = parse(
        " {\"b\": [1, -0, 1.50, 2E+3, 4e-5, true, false, null],\r\n\"a\": {}, \"b2\": \"\"}\t",
    )
    .unwrap();
    let numbers =
        ["1", "-0", "1.50", "2E+3", "4e-5"].map(|digits| Value::Number(digits.to_string()));
    let list = numbers
        .into_iter()
        .chain([Value::Bool(true), Value::Bool(false), Value::Null])
        .collect();
    let fields = [
        ("b", Value::List(list)),
        ("a", Value::Object(Vec::new())),
        ("b2", text("")),
    ];
    assert_eq!(
        parsed,
        Value::Object(
            fields
                .map(|(name, value)| (name.to_string(), value))
                .to_vec()
        )
    );
}

#[test]
fn repeated_field_keeps_its_first_place_and_last_value() {
    let parsed = parse(r#"{"a": 1, "b": 2, "a": 3}"#).unwrap();
    let fields = [("a", "3"), ("b", "2")]
        .map(|(name, digits)| (name.to_string(), Value::Number(digits.to_string())));
    assert_eq!(parsed, Value::Object(fields.to_vec()));
}

#[test]
fn escapes_become_letters() {
    assert_eq!(
        parse(r#""\"\\\/\b\f\n\r\t\ud55c\uD83D\uDE00한""#).unwrap(),
        text("\"\\/\u{8}\u{c}\n\r\t한😀한")
    );
}

#[test]
fn text_that_python_refuses_is_a_syntax_error() {
    for broken in [
        "",
        " ",
        "{",
        "[1,]",
        "{\"a\":1,}",
        "{a:1}",
        "{'a':1}",
        "01",
        "1.",
        ".5",
        "+1",
        "-",
        "1e",
        "tru",
        "nullx",
        "[1 2]",
        "{} {}",
        "\u{feff}{}",
        "\"a\nb\"",
        "\"a",
        "\"\\x\"",
        "\"\\u12\"",
        "\"\\u12g4\"",
        "\u{a0}1",
    ] {
        assert_eq!(parse(broken), Err(Error::Syntax), "{broken:?}");
    }
}

#[test]
fn half_of_a_surrogate_pair_spoils_only_its_own_text() {
    let parsed =
        parse(r#"{"cut": "가\ud83d", "late": "\udc00", "two": "\ud800\u0041", "next": 1}"#)
            .unwrap();
    for name in ["cut", "late", "two"] {
        assert_eq!(parsed.get(name), Some(&Value::BrokenText), "{name}");
    }
    assert_eq!(parsed.get("next"), Some(&Value::Number("1".to_string())));
    assert_eq!(parse(r#""\ud800\u12""#), Err(Error::Syntax));
}

#[test]
fn text_that_only_python_can_hold_is_unsupported() {
    let lists = "[".repeat(5000) + &"]".repeat(5000);
    let objects = "{\"a\":".repeat(5000) + "1" + &"}".repeat(5000);
    for only_python in [r#"{"\ud800": 1}"#, &lists, &objects] {
        assert_eq!(
            parse(only_python),
            Err(Error::Unsupported),
            "{only_python:.20}"
        );
    }
}
