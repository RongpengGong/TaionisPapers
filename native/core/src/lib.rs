use pyo3::prelude::*;

mod agent;
mod discovery;
mod library;
mod queue;
mod references;
mod reader;
mod relevance;
mod render_cache;
mod retrieval;
mod study;
#[path = "../../tokens.rs"]
mod tokens;

#[pymodule]
fn papermap_core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ABI", 1)?;
    m.add("VERSION", env!("CARGO_PKG_VERSION"))?;
    m.add_class::<agent::AgentProcess>()?;
    m.add_function(wrap_pyfunction!(discovery::title_tags, m)?)?;
    m.add_function(wrap_pyfunction!(discovery::discovery_scores, m)?)?;
    m.add_class::<library::Library>()?;
    m.add_class::<references::ReferenceIndex>()?;
    m.add_class::<reader::PdfLayout>()?;
    m.add_function(wrap_pyfunction!(study::study_pages, m)?)?;
    m.add_function(wrap_pyfunction!(relevance::split_mixed, m)?)?;
    m.add_function(wrap_pyfunction!(relevance::paper_order, m)?)?;
    m.add_function(wrap_pyfunction!(render_cache::render_victims, m)?)?;
    m.add_function(wrap_pyfunction!(queue::schedule, m)?)?;
    m.add_function(wrap_pyfunction!(queue::claim, m)?)?;
    m.add_function(wrap_pyfunction!(queue::complete, m)?)?;
    m.add_function(wrap_pyfunction!(retrieval::plan, m)?)?;
    m.add_function(wrap_pyfunction!(retrieval::scope_ids, m)?)?;
    m.add_function(wrap_pyfunction!(retrieval::prepare, m)?)
}
