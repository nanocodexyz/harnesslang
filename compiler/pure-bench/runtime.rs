use std::rc::Rc;

type Bytes = Rc<Vec<u8>>;

#[derive(Clone, Debug, PartialEq, Eq)]
enum Trap {
    Index,
    Byte,
    Bound(&'static str),
    Arithmetic(&'static str),
    Allocation,
    Lifecycle,
}

fn allocate(source: &[u8]) -> Result<Bytes, Trap> {
    let mut bytes = Vec::new();
    bytes
        .try_reserve_exact(source.len())
        .map_err(|_| Trap::Allocation)?;
    bytes.extend_from_slice(source);
    Ok(Rc::new(bytes))
}

fn byte_copy(bytes: &Bytes) -> Result<Bytes, Trap> {
    allocate(bytes)
}

fn byte_get(bytes: &Bytes, at: u64) -> Result<u64, Trap> {
    let at = usize::try_from(at).map_err(|_| Trap::Index)?;
    bytes
        .get(at)
        .map(|byte| u64::from(*byte))
        .ok_or(Trap::Index)
}

fn byte_slice(bytes: &Bytes, from: u64, to: u64) -> Result<Bytes, Trap> {
    let from = usize::try_from(from).map_err(|_| Trap::Index)?;
    let to = usize::try_from(to).map_err(|_| Trap::Index)?;
    allocate(bytes.get(from..to).ok_or(Trap::Index)?)
}

fn writable(bytes: &mut Bytes, extra: usize) -> Result<&mut Vec<u8>, Trap> {
    if Rc::get_mut(bytes).is_none() {
        *bytes = allocate(bytes)?;
    }
    let bytes = Rc::get_mut(bytes).expect("writable buffer has one owner");
    bytes.try_reserve(extra).map_err(|_| Trap::Allocation)?;
    Ok(bytes)
}

fn length_check(bytes: &Bytes, extra: usize, bound: u64, name: &'static str) -> Result<(), Trap> {
    let length = bytes.len().checked_add(extra).ok_or(Trap::Bound(name))?;
    if u64::try_from(length).map_err(|_| Trap::Bound(name))? > bound {
        return Err(Trap::Bound(name));
    }
    Ok(())
}

fn byte_push(bytes: &mut Bytes, value: u64, bound: u64, name: &'static str) -> Result<(), Trap> {
    let value = u8::try_from(value).map_err(|_| Trap::Byte)?;
    length_check(bytes, 1, bound, name)?;
    writable(bytes, 1)?.push(value);
    Ok(())
}

fn byte_append(
    bytes: &mut Bytes,
    more: &Bytes,
    bound: u64,
    name: &'static str,
) -> Result<(), Trap> {
    length_check(bytes, more.len(), bound, name)?;
    writable(bytes, more.len())?.extend_from_slice(more);
    Ok(())
}

enum Phase {
    Ready,
    Returned(Bytes),
    Trapped(Trap),
}

struct Adapter {
    input: Bytes,
    phase: Phase,
}

fn admit_input_length(length: u64) -> Result<u32, Trap> {
    if length > u64::from(u32::MAX) || length > INPUT_BYTES_MAX {
        return Err(Trap::Bound("flat_bytes_max"));
    }
    u32::try_from(length).map_err(|_| Trap::Bound("flat_bytes_max"))
}

impl Adapter {
    fn prepare(input: &[u8]) -> Result<Self, Trap> {
        let length = u64::try_from(input.len()).map_err(|_| Trap::Bound("flat_bytes_max"))?;
        admit_input_length(length)?;
        Ok(Self {
            input: allocate(input)?,
            phase: Phase::Ready,
        })
    }

    fn reset(&mut self) {
        self.phase = Phase::Ready;
    }

    fn run(&mut self) -> Result<(), Trap> {
        if !matches!(self.phase, Phase::Ready) {
            return Err(Trap::Lifecycle);
        }
        self.phase = match encode_raw(self.input.clone()) {
            Ok(bytes) => {
                if bytes.len() as u64 > OUTPUT_BYTES_MAX {
                    Phase::Trapped(Trap::Bound("module_bytes_max"))
                } else {
                    Phase::Returned(bytes)
                }
            }
            Err(trap) => Phase::Trapped(trap),
        };
        match &self.phase {
            Phase::Trapped(trap) => Err(trap.clone()),
            _ => Ok(()),
        }
    }

    fn output(&self) -> Result<&[u8], Trap> {
        match &self.phase {
            Phase::Returned(bytes) => Ok(bytes),
            Phase::Trapped(trap) => Err(trap.clone()),
            Phase::Ready => Err(Trap::Lifecycle),
        }
    }
}
