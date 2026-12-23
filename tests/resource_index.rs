use modsync::resource_index::{canonical_page_url, canonical_url, mod_page_guid};

#[test]
fn page_identity_discards_provider_version_selectors() {
    let deadlystream_page = "https://deadlystream.com/files/file/4242-test-mod/";
    let deadlystream_revision = "https://www.deadlystream.com/files/file/4242-test-mod/?r=1002";
    assert_eq!(
        canonical_page_url(deadlystream_page),
        "https://deadlystream.com/files/file/4242"
    );
    assert_eq!(
        canonical_page_url(deadlystream_page),
        canonical_page_url(deadlystream_revision)
    );
    assert_eq!(
        mod_page_guid(deadlystream_page),
        mod_page_guid(deadlystream_revision)
    );
    assert_ne!(
        canonical_url(deadlystream_page),
        canonical_url(deadlystream_revision)
    );

    let nexus_page = "https://www.nexusmods.com/kotor/mods/4242?tab=files&file_id=101";
    let nexus_revision = "nxm://kotor/mods/4242/files/102?key=ephemeral&expires=999";
    assert_eq!(
        canonical_page_url(nexus_page),
        "https://nexusmods.com/kotor/mods/4242"
    );
    assert_eq!(
        canonical_page_url(nexus_page),
        canonical_page_url(nexus_revision)
    );
    assert_eq!(mod_page_guid(nexus_page), mod_page_guid(nexus_revision));
    assert_ne!(canonical_url(nexus_page), canonical_url(nexus_revision));
}

#[test]
fn page_guids_are_idempotent_and_distinct_between_pages() {
    let first = "https://deadlystream.com/files/file/4242-test-mod/";
    let equivalent = "http://www.deadlystream.com/files/file/4242-test-mod/?tab=comments";
    let other = "https://deadlystream.com/files/file/4243-other-mod/";
    assert_eq!(mod_page_guid(first), mod_page_guid(first));
    assert_eq!(mod_page_guid(first), mod_page_guid(equivalent));
    assert_ne!(mod_page_guid(first), mod_page_guid(other));
}
