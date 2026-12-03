use serde::{Deserialize, Serialize};
use url::Url;

pub const MAX_TABS: usize = 20;
#[derive(Default)]
pub struct ClosedTabs(Vec<String>);
impl ClosedTabs {
    pub fn remember(&mut self, url: String) {
        if !allowed_url(&url) || url == "about:blank" {
            return;
        }
        self.0.push(url);
        if self.0.len() > 10 {
            self.0.remove(0);
        }
    }
    pub fn last(&self) -> Option<&str> {
        self.0.last().map(String::as_str)
    }
    pub fn restored(&mut self) {
        self.0.pop();
    }
}
#[derive(Clone, Serialize, Deserialize)]
pub struct Page {
    pub url: String,
    pub title: String,
}
#[derive(Default, Serialize, Deserialize)]
pub struct SavedBrowser {
    pub tabs: Vec<String>,
    pub bookmarks: Vec<Page>,
    pub history: Vec<Page>,
}

/// Only browser web navigation is accepted. Never dispatch OS protocols or scripts.
pub fn allowed_url(value: &str) -> bool {
    if value.len() > 8192 || value.chars().any(char::is_control) {
        return false;
    }
    if value == "about:blank" {
        return true;
    }
    Url::parse(value)
        .is_ok_and(|url| matches!(url.scheme(), "http" | "https") && url.host_str().is_some() && url.username().is_empty() && url.password().is_none())
}

/// Use a fresh Google sign-in in the full browser instead of transferring OAuth state.
pub fn external_url(value: &str) -> Option<String> {
    if !allowed_url(value) || value == "about:blank" {
        return None;
    }
    let url = Url::parse(value).ok()?;
    if url.host_str() == Some("accounts.google.com") {
        return Some("https://accounts.google.com/".into());
    }
    Some(url.into())
}

/// The toolbar is bundled HTML, which WebView2 reports as a data: navigation. Allow
/// that once, so nothing a toolbar page does can navigate it anywhere else.
pub fn toolbar_navigation(url: &str, first_navigation: bool) -> bool {
    first_navigation && url.starts_with("data:text/html")
}

pub fn address(value: &str) -> Result<String, String> {
    let text = value.trim();
    if text.len() > 8192 || text.chars().any(char::is_control) {
        return Err("Address is too long or contains control characters.".into());
    }
    if text.is_empty() {
        return Ok("about:blank".into());
    }
    let has_scheme = text.contains("://")
        || ["about:", "javascript:", "file:", "data:", "mailto:", "shell:"].iter().any(|prefix| text.to_ascii_lowercase().starts_with(prefix));
    let candidate = if has_scheme {
        text.to_owned()
    } else if !text.contains(char::is_whitespace) && (text.contains('.') || text.starts_with("localhost") || text.starts_with("127.0.0.1")) {
        format!("{}://{text}", if text.starts_with("localhost") || text.starts_with("127.0.0.1") { "http" } else { "https" })
    } else {
        let mut search = Url::parse("https://duckduckgo.com/").unwrap();
        search.query_pairs_mut().append_pair("q", text);
        search.into()
    };
    if !allowed_url(&candidate) {
        return Err("Use an HTTP/HTTPS address or a search. Scripts, local files, and external app protocols are not opened.".into());
    }
    if candidate == "about:blank" {
        return Ok(candidate);
    }
    Ok(Url::parse(&candidate).map_err(|_| "Invalid address.")?.into())
}

pub fn bookmark_key(value: &str) -> Option<String> {
    if !allowed_url(value) || value == "about:blank" {
        return None;
    }
    let mut url = Url::parse(value).ok()?;
    url.set_fragment(None);
    Some(url.into())
}

impl SavedBrowser {
    pub fn sanitize(&mut self) {
        self.tabs.retain(|url| allowed_url(url));
        self.tabs.truncate(MAX_TABS);
        for pages in [&mut self.bookmarks, &mut self.history] {
            pages.retain(|page| allowed_url(&page.url) && page.url != "about:blank");
            pages.truncate(1000);
            for page in pages {
                page.title = page.title.chars().take(250).collect();
            }
        }
    }
    pub fn visit(&mut self, page: Page) {
        if !allowed_url(&page.url) || page.url == "about:blank" {
            return;
        }
        self.history.retain(|entry| entry.url != page.url);
        self.history.insert(0, page);
        self.history.truncate(1000);
    }
    pub fn toggle_bookmark(&mut self, page: Page) {
        let Some(key) = bookmark_key(&page.url) else {
            return;
        };
        if let Some(index) = self.bookmarks.iter().position(|entry| bookmark_key(&entry.url).as_ref() == Some(&key)) {
            self.bookmarks.remove(index);
        } else if self.bookmarks.len() < 1000 {
            self.bookmarks.push(Page { url: key, title: page.title });
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn closed_tabs_keep_only_ten_valid_recent_urls() {
        let mut closed = ClosedTabs::default();
        for index in 0..12 {
            closed.remember(format!("https://example.com/{index}"));
        }
        closed.remember("javascript:alert(1)".into());
        closed.remember("about:blank".into());
        for index in (2..12).rev() {
            assert_eq!(closed.last(), Some(format!("https://example.com/{index}").as_str()));
            closed.restored();
        }
        assert!(closed.last().is_none());
    }
    #[test]
    fn toolbar_loads_its_bundled_page_once_and_nothing_else() {
        assert!(toolbar_navigation("data:text/html;charset=utf-8;base64,PGh0bWw+", true));
        assert!(!toolbar_navigation("data:text/html;charset=utf-8;base64,PGh0bWw+", false));
        assert!(!toolbar_navigation("https://example.com/", true));
        assert!(!toolbar_navigation("about:blank", false));
    }
    #[test]
    fn external_browser_requires_web_url_and_drops_google_oauth_state() {
        assert_eq!(external_url("https://accounts.google.com/o/oauth2/auth?state=secret").as_deref(), Some("https://accounts.google.com/"));
        assert_eq!(external_url("https://mail.google.com/").as_deref(), Some("https://mail.google.com/"));
        assert_eq!(external_url("file:///C:/secret"), None);
        assert_eq!(external_url("https://user:password@example.com"), None);
    }

    #[test]
    fn navigation_never_dispatches_scripts_or_credentials() {
        for url in ["javascript:alert(1)", "file:///C:/secret", "data:text/html,test", "https://user:password@example.com", "ms-settings://privacy"] {
            assert!(!allowed_url(url));
        }
        assert!(address("JAVASCRIPT:alert(1)").is_err());
    }
    #[test]
    fn hostnames_and_searches_are_distinct() {
        assert_eq!(address("example.com/a").unwrap(), "https://example.com/a");
        assert_eq!(address("localhost:8080").unwrap(), "http://localhost:8080/");
        assert_eq!(Url::parse(&address("a b & c").unwrap()).unwrap().query_pairs().next().unwrap().1, "a b & c");
    }
    #[test]
    fn bookmarks_ignore_fragment_but_keep_query() {
        let mut saved = SavedBrowser::default();
        saved.toggle_bookmark(Page { url: "https://example.com/?a=1#one".into(), title: "One".into() });
        saved.toggle_bookmark(Page { url: "https://example.com/?a=1#two".into(), title: "Two".into() });
        assert!(saved.bookmarks.is_empty());
    }
    #[test]
    fn restored_state_rejects_unsafe_entries_and_bounds_tabs() {
        let mut saved = SavedBrowser { tabs: vec!["https://example.com".into(); 100], ..Default::default() };
        saved.tabs.insert(0, "javascript:alert(1)".into());
        saved.sanitize();
        assert_eq!(saved.tabs.len(), MAX_TABS);
        assert!(saved.tabs.iter().all(|url| allowed_url(url)));
    }
}
