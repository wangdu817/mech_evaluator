"""Append full adaptive histories to disk with a bounded row buffer."""
from pathlib import Path
from collections import deque
import uuid
import h5py
import numpy as np


class DiskHistory:
    scalar_names = ('time', 'temperature', 'pressure', 'volume')
    vector_names = ('mole_fractions', 'mass_fractions', 'concentrations')

    def __init__(self, directory, species_count, buffer_rows=256):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / ('.history-'+uuid.uuid4().hex+'.h5.tmp')
        self.file = h5py.File(self.path, 'w')
        self.file.attrs['complete'] = False
        self.buffer_rows = buffer_rows
        self.buffer = []
        self.rows_written = 0
        self.species_count = species_count
        for name in self.scalar_names:
            self.file.create_dataset(name, shape=(0,), maxshape=(None,), chunks=(buffer_rows,), dtype='f8', compression='gzip')
        for name in self.vector_names:
            self.file.create_dataset(name, shape=(0,species_count), maxshape=(None,species_count),
                                     chunks=(buffer_rows,species_count), dtype='f8', compression='gzip')

    @property
    def buffered_bytes(self):
        return sum(32 + sum(v.nbytes for v in row[4:]) for row in self.buffer)

    def record(self, reactor, elapsed):
        self.record_snapshot(self.snapshot(reactor, elapsed))

    @staticmethod
    def snapshot(reactor, elapsed):
        phase = reactor.phase
        return (float(elapsed), float(reactor.T), float(phase.P), float(reactor.volume),
                phase.X.copy(), phase.Y.copy(), phase.concentrations.copy()*1000)

    def record_snapshot(self, row):
        self.buffer.append(row)
        if len(self.buffer) >= self.buffer_rows:
            self.flush()

    def flush(self):
        if not self.buffer:
            return
        end = self.rows_written+len(self.buffer)
        for index, name in enumerate(self.scalar_names+self.vector_names):
            dataset = self.file[name]
            dataset.resize(end, axis=0)
            dataset[self.rows_written:end] = np.asarray([r[index] for r in self.buffer])
        self.rows_written = end
        self.buffer.clear()
        self.file.flush()

    def __getitem__(self, name):
        self.flush()
        return self.file[name]

    def insert_snapshots(self, rows):
        """Insert a few ignition-neighborhood states using bounded block moves."""
        self.flush()
        for row in rows:
            times = self.file['time'][:]
            index = int(np.searchsorted(times, row[0]))
            if index < len(times) and times[index] == row[0]:
                continue
            for column, name in enumerate(self.scalar_names + self.vector_names):
                dataset = self.file[name]
                dataset.resize(self.rows_written + 1, axis=0)
                for end in range(self.rows_written, index, -self.buffer_rows):
                    start = max(index, end - self.buffer_rows)
                    dataset[start+1:end+1] = dataset[start:end]
                dataset[index] = row[column]
            self.rows_written += 1

    def finish(self, destination, attrs):
        self.flush()
        for name, value in attrs.items():
            self.file.attrs[name] = value
        self.file.attrs['complete'] = True
        self.file.flush()
        self.file.close()
        self.path.replace(destination)

    def close(self):
        if self.file.id.valid:
            self.file.close()
        # Remove only this object's unique unfinished work file.
        self.path.unlink(missing_ok=True)


class IgnitionHistory(DiskHistory):
    """Sample full states in physical time, retaining the signal at every step."""
    def __init__(self, directory, species_count, interval, target, definition, signal_units):
        super().__init__(directory, species_count)
        self.interval = interval
        self.target = target
        self.definition = definition
        self.next_output = 0.0
        self.last_saved_time = None
        self.last_snapshot = None
        self.recent = deque(maxlen=5)
        self.peak_rows = []
        self.peak_signal = -np.inf
        self.signal_buffer = []
        self.signal_rows = 0
        self.file.attrs['trajectory_sampling_interval'] = interval
        self.file.attrs['ignition_signal_units'] = signal_units
        for name in ('ignition_time', 'ignition_signal'):
            self.file.create_dataset(name, shape=(0,), maxshape=(None,),
                chunks=(self.buffer_rows,), dtype='f8', compression='gzip', shuffle=True)

    def record(self, reactor, elapsed):
        value = float(self.target(reactor))
        row = self.snapshot(reactor, elapsed)
        self.signal_buffer.append((float(elapsed), value))
        if self.interval == 0 or elapsed >= self.next_output:
            self.record_snapshot(row)
            self.last_saved_time = elapsed
            if self.interval > 0:
                self.next_output = (np.floor(elapsed / self.interval) + 1) * self.interval
        self.last_snapshot = row
        if self.interval > 0:
            self.recent.append((row, value))
            if len(self.recent) == 5:
                values = np.array([point[1] for point in self.recent])
                if self.definition in {'d/dt max', 'd/dt max extrapolated'}:
                    times = np.array([point[0][0] for point in self.recent])
                    signal = np.gradient(values, times, edge_order=2)[1:-1]
                else:
                    signal = values[1:-1]
                if signal[1] > max(signal[0], signal[2], self.peak_signal):
                    self.peak_signal = signal[1]
                    self.peak_rows = [point[0] for point in self.recent]
        if len(self.signal_buffer) >= self.buffer_rows:
            self.flush()

    def flush(self):
        super().flush()
        if not self.signal_buffer:
            return
        end = self.signal_rows + len(self.signal_buffer)
        for column, name in enumerate(('ignition_time', 'ignition_signal')):
            dataset = self.file[name]
            dataset.resize(end, axis=0)
            dataset[self.signal_rows:end] = np.asarray([row[column] for row in self.signal_buffer])
        self.signal_rows = end
        self.signal_buffer.clear()
        self.file.flush()

    def complete_sampling(self):
        if self.last_snapshot is not None and self.last_saved_time != self.last_snapshot[0]:
            self.record_snapshot(self.last_snapshot)
            self.last_saved_time = self.last_snapshot[0]
        if self.peak_rows:
            self.insert_snapshots(self.peak_rows)
        self.flush()
