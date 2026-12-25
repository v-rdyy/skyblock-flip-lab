use bazaar_ingest::replay::run;
use std::io;

fn main() -> anyhow::Result<()> {
    let request = serde_json::from_reader(io::stdin().lock())?;
    let report = run(request)?;
    serde_json::to_writer(io::stdout().lock(), &report)?;
    Ok(())
}
