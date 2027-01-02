//! An offline tutor: five situations. Write the line, and it says what is wrong
//! with it. No hub and no room is needed.

use crate::dialect::{Books, Read, CODE};
use crate::frame::Name;
use crate::lang::{Line, Verb};
use std::collections::HashMap;

struct Situation {
    story: &'static str,
    to: &'static [&'static str], // "*" for all
    verbs: &'static [Verb],
    tag: Option<&'static str>,
    deadline: bool,
    must_say: &'static [&'static str],
    model: &'static str,
}

const SITUATIONS: &[Situation] = &[
    Situation {
        story: "You are the master. Ask bob and carol whether they are ready, and give them 30 seconds.",
        to: &["bob", "carol"],
        verbs: &[Verb::Ask],
        tag: None,
        deadline: true,
        must_say: &[],
        model: "bob,carol ?ready/30 can you start",
    },
    Situation {
        story: "hub sent you: !lint run ruff on src. Take the task.",
        to: &["hub"],
        verbs: &[Verb::Claim],
        tag: Some("lint"),
        deadline: false,
        must_say: &[],
        model: "hub #lint",
    },
    Situation {
        story: "The task lint is done: ruff found 0 errors. Report it to hub, with the evidence.",
        to: &["hub"],
        verbs: &[Verb::Done],
        tag: Some("lint"),
        deadline: false,
        must_say: &["0"],
        model: "hub +lint 0 errors",
    },
    Situation {
        story: "alice asked: ?port which port does the server use. You believe it is 8080 but have not \
checked. Answer.",
        to: &["alice"],
        verbs: &[Verb::Unsure],
        tag: Some("port"),
        deadline: false,
        must_say: &["8080"],
        model: "alice %port 8080",
    },
    Situation {
        story: "You are the master. The job under the tag ship is over: tell everyone.",
        to: &["*"],
        verbs: &[Verb::Finished],
        tag: Some("ship"),
        deadline: false,
        must_say: &[],
        model: "* .ship",
    },
];

fn check(number: usize, typed: &str) -> Result<String, String> {
    let situation = &SITUATIONS[number];
    let books = Books::default();
    let line = Line::parse(typed.as_bytes()).map_err(String::from)?;
    let mut parts = typed.splitn(3, ' ');
    let text = parts.nth(2).unwrap_or("");
    let wire = books.encode(text, CODE, &HashMap::new())?;
    let shown = books.expand(&wire, Read::Long, 4096).map(|e| e.text).unwrap_or_default();

    let wanted_all = situation.to == ["*"];
    let right_to = if wanted_all {
        line.to.all
    } else {
        !line.to.all
            && line.to.names().len() == situation.to.len()
            && situation.to.iter().all(|name| Name::new(name).is_some_and(|n| line.to.names().contains(&n)))
    };
    if !right_to {
        return Err(format!("It should be for {}.", situation.to.join(",")));
    }
    if !situation.verbs.contains(&line.verb) {
        return Err(format!("The verb for this is {}.", situation.verbs[0].sign()));
    }
    if let Some(tag) = situation.tag {
        if line.tag.as_str() != tag {
            return Err(format!("Use the tag of the request, {tag}."));
        }
    }
    if situation.deadline && line.deadline != Some(30) {
        return Err("Set the deadline: /30 after the tag.".into());
    }
    if let Some(missing) = situation.must_say.iter().find(|word| !shown.contains(*word)) {
        return Err(format!("Say what was found: {missing} is missing."));
    }
    let mut out = String::new();
    line.write_head(true, &mut out);
    Ok(format!("Good. It reads: {out} {shown}").trim_end().to_string())
}

pub fn run(args: &[String]) -> Result<i32, String> {
    match args {
        [] => {
            println!("{}\n", crate::side::RULES);
            println!("Five situations. Check your line for each with: alien practice N 'LINE'\n");
            for (number, situation) in SITUATIONS.iter().enumerate() {
                println!("{}. {}", number + 1, situation.story);
            }
            Ok(0)
        }
        [number, line] => {
            let number: usize = number
                .parse()
                .ok()
                .filter(|n| (1..=SITUATIONS.len()).contains(n))
                .ok_or(format!("A situation is 1 to {}.", SITUATIONS.len()))?;
            match check(number - 1, line) {
                Ok(good) => {
                    println!("{good}");
                    Ok(0)
                }
                Err(why) => {
                    println!("Not yet: {why}");
                    println!("One way to write it: {}", SITUATIONS[number - 1].model);
                    Ok(1)
                }
            }
        }
        _ => Err("Usage: alien practice [N 'LINE']. Quote the line.".into()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_model_line_passes_its_own_situation() {
        for (number, situation) in SITUATIONS.iter().enumerate() {
            check(number, situation.model).unwrap();
            assert!(check(number, "nonsense").is_err());
            assert!(check(number, "zed ~zz nothing").is_err());
        }
    }
}
