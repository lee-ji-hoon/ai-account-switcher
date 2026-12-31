//! Python `json.loads` 와 같은 글을 받아들이는 JSON 읽기. 필드 순서와 수의 글자를 그대로 둔다.

#[cfg(test)]
mod tests;

// 이보다 깊으면 옛 판에 넘긴다. 재귀로 읽어 스택을 넘기면 프로세스가 죽는다.
const MAX_DEPTH: usize = 200;

#[derive(Debug, Clone, PartialEq)]
pub(crate) enum Value {
    Null,
    Bool(bool),
    Number(String),
    Text(String),
    /// 짝 없는 서로게이트가 든 글. Python 은 담지만 Rust 의 문자열은 담지 못한다.
    BrokenText,
    List(Vec<Value>),
    Object(Vec<(String, Value)>),
}

#[derive(Debug, PartialEq)]
pub(crate) enum Error {
    /// Python 도 JSON 이 아니라고 하는 글.
    Syntax,
    /// Python 은 읽지만 여기서는 담지 못하는 글(너무 깊은 중첩, 이름이 깨진 필드).
    Unsupported,
}

impl Value {
    pub(crate) fn get(&self, name: &str) -> Option<&Value> {
        match self {
            Value::Object(fields) => fields
                .iter()
                .find(|(key, _)| key == name)
                .map(|(_, value)| value),
            _ => None,
        }
    }

    pub(crate) fn as_str(&self) -> Option<&str> {
        match self {
            Value::Text(text) => Some(text),
            _ => None,
        }
    }
}

pub(crate) fn parse(text: &str) -> Result<Value, Error> {
    let mut reader = Reader { text, at: 0 };
    reader.skip_space();
    let value = reader.value(0)?;
    reader.skip_space();
    if reader.at == text.len() {
        Ok(value)
    } else {
        Err(Error::Syntax)
    }
}

struct Reader<'a> {
    text: &'a str,
    at: usize,
}

impl Reader<'_> {
    fn peek(&self) -> Option<u8> {
        self.text.as_bytes().get(self.at).copied()
    }

    fn skip_space(&mut self) {
        while matches!(self.peek(), Some(b' ' | b'\t' | b'\n' | b'\r')) {
            self.at += 1;
        }
    }

    fn take(&mut self, word: &str) -> bool {
        let found = self.text.as_bytes()[self.at..].starts_with(word.as_bytes());
        if found {
            self.at += word.len();
        }
        found
    }

    fn expect(&mut self, word: &str) -> Result<(), Error> {
        if self.take(word) {
            Ok(())
        } else {
            Err(Error::Syntax)
        }
    }

    fn value(&mut self, depth: usize) -> Result<Value, Error> {
        if depth > MAX_DEPTH {
            return Err(Error::Unsupported);
        }
        match self.peek().ok_or(Error::Syntax)? {
            b'{' => self.object(depth),
            b'[' => self.list(depth),
            b'"' => Ok(self.string()?.map_or(Value::BrokenText, Value::Text)),
            b'n' => self.expect("null").map(|()| Value::Null),
            b't' => self.expect("true").map(|()| Value::Bool(true)),
            b'f' => self.expect("false").map(|()| Value::Bool(false)),
            _ => self.number(),
        }
    }

    fn object(&mut self, depth: usize) -> Result<Value, Error> {
        let mut fields: Vec<(String, Value)> = Vec::new();
        self.expect("{")?;
        self.skip_space();
        if self.take("}") {
            return Ok(Value::Object(fields));
        }
        loop {
            let name = self.string()?.ok_or(Error::Unsupported)?;
            self.skip_space();
            self.expect(":")?;
            self.skip_space();
            let value = self.value(depth + 1)?;
            match fields.iter_mut().find(|(key, _)| *key == name) {
                Some(field) => field.1 = value,
                None => fields.push((name, value)),
            }
            self.skip_space();
            if self.take("}") {
                return Ok(Value::Object(fields));
            }
            self.expect(",")?;
            self.skip_space();
        }
    }

    fn list(&mut self, depth: usize) -> Result<Value, Error> {
        let mut items = Vec::new();
        self.expect("[")?;
        self.skip_space();
        if self.take("]") {
            return Ok(Value::List(items));
        }
        loop {
            items.push(self.value(depth + 1)?);
            self.skip_space();
            if self.take("]") {
                return Ok(Value::List(items));
            }
            self.expect(",")?;
            self.skip_space();
        }
    }

    fn number(&mut self) -> Result<Value, Error> {
        let start = self.at;
        for constant in ["NaN", "Infinity", "-Infinity"] {
            if self.take(constant) {
                return Ok(Value::Number(constant.to_string()));
            }
        }
        self.take("-");
        if !self.take("0") && self.digits() == 0 {
            return Err(Error::Syntax);
        }
        let whole = self.at;
        if self.take(".") && self.digits() == 0 {
            self.at = whole;
        }
        let before_exponent = self.at;
        if self.take("e") || self.take("E") {
            if !self.take("+") {
                self.take("-");
            }
            if self.digits() == 0 {
                self.at = before_exponent;
            }
        }
        Ok(Value::Number(self.text[start..self.at].to_string()))
    }

    fn digits(&mut self) -> usize {
        let start = self.at;
        while matches!(self.peek(), Some(b'0'..=b'9')) {
            self.at += 1;
        }
        self.at - start
    }

    /// 짝 없는 서로게이트가 있으면 끝까지 읽고 None.
    fn string(&mut self) -> Result<Option<String>, Error> {
        self.expect("\"")?;
        let mut text = Some(String::new());
        loop {
            let start = self.at;
            while !matches!(self.peek(), None | Some(b'"' | b'\\' | 0..=0x1f)) {
                self.at += 1;
            }
            if let Some(text) = &mut text {
                text.push_str(&self.text[start..self.at]);
            }
            if self.take("\"") {
                return Ok(text);
            }
            self.expect("\\")?;
            let letter = self.escaped()?;
            text = text.zip(letter).map(|(mut text, letter)| {
                text.push(letter);
                text
            });
        }
    }

    fn escaped(&mut self) -> Result<Option<char>, Error> {
        let letter = self.peek().ok_or(Error::Syntax)?;
        self.at += 1;
        Ok(Some(match letter {
            b'"' => '"',
            b'\\' => '\\',
            b'/' => '/',
            b'b' => '\u{8}',
            b'f' => '\u{c}',
            b'n' => '\n',
            b'r' => '\r',
            b't' => '\t',
            b'u' => return self.unicode(),
            _ => return Err(Error::Syntax),
        }))
    }

    fn unicode(&mut self) -> Result<Option<char>, Error> {
        let first = self.hex4()?;
        if !(0xd800..0xdc00).contains(&first) {
            return Ok(char::from_u32(first));
        }
        let after_first = self.at;
        if self.take("\\u") {
            let second = self.hex4()?;
            if (0xdc00..0xe000).contains(&second) {
                return Ok(char::from_u32(
                    0x10000 + ((first - 0xd800) << 10) + (second - 0xdc00),
                ));
            }
        }
        self.at = after_first;
        Ok(None)
    }

    fn hex4(&mut self) -> Result<u32, Error> {
        let digits = self
            .text
            .as_bytes()
            .get(self.at..self.at + 4)
            .ok_or(Error::Syntax)?;
        let mut number = 0;
        for digit in digits {
            number = number * 16 + (*digit as char).to_digit(16).ok_or(Error::Syntax)?;
        }
        self.at += 4;
        Ok(number)
    }
}
